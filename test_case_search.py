from datetime import datetime
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

import case_search


class CaseSearchTest(unittest.TestCase):
    def test_exact_card_lookup_with_nearest_future_hearing_and_partial_outage(self):
        found = "noyabrsky--ynao.sudrf.ru"
        unavailable = "salehardsky--ynao.sudrf.ru"
        number = "5-123/2026"
        card = "/modules.php?name=sud_delo&srv_num=1&name_op=case&case_id=17"

        def fetch(url):
            parts = urlsplit(url)
            if parts.hostname == unavailable:
                raise subprocess.TimeoutExpired("curl", 8)
            query = parse_qs(parts.query)
            if query["name_op"] == ["sr"]:
                self.assertEqual(query["adm_case__CASE_NUMBERSS"], [number])
                return (
                    f'<a href="{card}">5-123/2026</a>'
                    f'<a href="{card.replace("17", "18")}">5-1234/2026</a>'
                    f'<a href="https://example.org{card}">5-123/2026</a>'
                )
            self.assertEqual(parts.path + "?" + parts.query, card)
            return """
                <div id="cont2"><table>
                <tr><td>Судебное заседание</td><td>08.12.2026</td><td>10:00</td><td>Рассмотрено</td></tr>
                <tr><td>Судебное заседание</td><td>13.12.2026</td><td>09:00</td><td>Отменено</td></tr>
                <tr><td>Судебное заседание</td><td>15.12.2026</td><td>14:30</td><td></td></tr>
                <tr><td>Судебное заседание</td><td>16.12.2026</td><td>09:00</td><td></td></tr>
                </table></div>
            """

        with (
            tempfile.TemporaryDirectory() as temp,
            mock.patch.object(case_search, "COURTS", {found: "Ноябрьский суд", unavailable: "Салехардский суд"}),
            mock.patch.object(case_search, "fetch", side_effect=fetch),
        ):
            result = case_search.find(number, datetime(2026, 12, 12, 14), Path(temp))
            self.assertEqual(result.total_matches, 1)
            self.assertEqual(result.unavailable, 1)
            self.assertEqual(result.matches[0].url, f"https://{found}{card}")
            self.assertIn("15.12.2026 в 14:30", case_search.format_result(number, result))

    def test_saved_report_keeps_a_card_when_the_court_is_unavailable(self):
        host = "noyabrsky--ynao.sudrf.ru"
        card = f"https://{host}/modules.php?name=sud_delo&name_op=case&case_id=17"
        with (
            tempfile.TemporaryDirectory() as temp,
            mock.patch.object(case_search, "COURTS", {host: "Ноябрьский суд"}),
            mock.patch.object(case_search, "fetch", side_effect=subprocess.TimeoutExpired("curl", 8)),
        ):
            root = Path(temp)
            report = root / "weekly-sgsn" / "2026-12-14" / "report.csv"
            report.parent.mkdir(parents=True)
            report.write_text(
                "Номер дела,Дата заседания,Время,Ссылка на карточку,Результат / статус\n"
                f"5-123/2026,2026-12-15,09:00,{card},Отменено\n"
                f"5-123/2026,2026-12-16,09:00,{card},\n",
                encoding="utf-8-sig",
            )
            result = case_search.find("5-123/2026", datetime(2026, 12, 12, 14), root)
            self.assertEqual(result.matches[0].url, card)
            self.assertEqual(result.unavailable, 1)
            self.assertIn("В сохранённой выгрузке — 16.12.2026 в 09:00", case_search.format_result("5-123/2026", result))


if __name__ == "__main__":
    unittest.main()
