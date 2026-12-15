from datetime import datetime
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock
from zoneinfo import ZoneInfo

import case_search
import case_tracking


class CaseTrackingTest(unittest.TestCase):
    def test_one_hourly_check_for_shared_case_and_notifications_only_on_change(self):
        host = "noyabrsky--ynao.sudrf.ru"
        card = f"https://{host}/modules.php?name=sud_delo&name_op=case&case_id=17"
        zone = ZoneInfo("Asia/Yekaterinburg")
        baseline = '<div id="cont2"><tr><td>Судебное заседание</td><td>17.12.2026</td><td>10:00</td><td></td></tr></div>'
        changed = """
            <div id="cont2">
            <tr><td>Судебное заседание</td><td>17.12.2026</td><td>10:00</td><td>Отменено</td></tr>
            <tr><td>Судебное заседание</td><td>17.12.2026</td><td>14:30</td><td></td></tr>
            </div>
        """
        with tempfile.TemporaryDirectory() as temp:
            with mock.patch.object(case_tracking, "DATABASE", Path(temp) / "tracking.sqlite3"):
                match = case_search.Match(host, card, events=case_search.hearing_events(baseline))
                self.assertTrue(case_tracking.subscribe("41", "5-123/2026", match))
                self.assertTrue(case_tracking.subscribe("42", "5-123/2026", match))
                self.assertFalse(case_tracking.subscribe("42", "5-123/2026", match))
                with mock.patch.object(case_search, "fetch", side_effect=[subprocess.TimeoutExpired("curl", 8), changed, changed]) as fetch:
                    first = datetime(2026, 12, 16, 8, tzinfo=zone)
                    case_tracking.check_due(first.replace(hour=7), {"41", "42"})
                    case_tracking.check_due(first.replace(day=19), {"41", "42"})
                    fetch.assert_not_called()
                    case_tracking.check_due(first, {"41", "42"})
                    case_tracking.check_due(first.replace(minute=10), {"41", "42"})
                    self.assertIsNone(case_tracking.claim_notification(int(first.timestamp())))
                    fetch.assert_called_once_with(card)

                    next_hour = first.replace(hour=9)
                    case_tracking.check_due(next_hour, {"41", "42"})
                    self.assertEqual(fetch.call_count, 2)
                    stamp = int(next_hour.timestamp())
                    item = case_tracking.claim_notification(stamp)
                    self.assertIn("Отменено или отложено заседание — 17.12.2026 в 10:00", item["text"])
                    self.assertIn("Новое время заседания — 17.12.2026 в 14:30", item["text"])
                    case_tracking.delete_notification(item["id"])
                    second = case_tracking.claim_notification(stamp)
                    self.assertEqual({item["user_id"], second["user_id"]}, {"41", "42"})
                    case_tracking.delete_notification(second["id"])
                    case_tracking.check_due(next_hour.replace(hour=10), {"41", "42"})
                    self.assertIsNone(case_tracking.claim_notification(stamp + 3600))
                    self.assertEqual(fetch.call_count, 3)
