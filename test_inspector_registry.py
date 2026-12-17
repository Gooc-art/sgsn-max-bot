import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree
from zipfile import ZipFile

import employee_registry
import inspector_registry as registry
from sud_export import write_xlsx


class InspectorRegistryTest(unittest.TestCase):
    def test_inspection_report_uses_calendar_period_overlap_and_preserves_relative_terms(self):
        def row(stage, term, event=""):
            return ["Объект", "Организация", stage, event, term, "", "", ""]

        rows = [
            registry.CHECK_HEADERS,
            row("Явный срок", "31.03.2027 — 01.04.2027", "01.03.2027"),
            row("По событию", "10 рабочих дней", "15 апреля 2027"),
            row("План квартала", "II квартал 2027 г."),
            row("План месяца", "Апрель 2027"),
            row("Событие позже", "15.03.2027", "01.04.2027"),
            row("По событию позже", "не позднее 5 рабочих дней", "01.07.2027"),
            row("Не хватает даты", "10 рабочих дней"),
            row("Неверная дата", "31.04.2027", "01.04.2027"),
        ]
        period = registry.periods("quarter", 2027)[1]
        self.assertEqual((period.start, period.end), (date(2027, 4, 1), date(2027, 6, 30)))
        included, undated = registry.checks_in_period(rows, period)
        self.assertEqual([item[2] for item in included[1:]], ["Явный срок", "По событию", "План квартала", "План месяца"])
        self.assertEqual(included[1][4], "с 31.03.2027 по 01.04.2027")
        self.assertIn("по дате события", included[2][-1])
        self.assertEqual(undated, 2)
        self.assertEqual(registry.periods("month", 2028)[1].end, date(2028, 2, 29))
        self.assertEqual(registry.periods("half", 2027)[1].start, date(2027, 7, 1))
        self.assertEqual(registry.periods("year", 2027)[0].end, date(2027, 12, 31))

    def test_adjacent_checks_on_one_object_remain_separate(self):
        rows = [
            registry.CHECK_HEADERS,
            ["Дом", "", "Проверка № 1", "", "08.06.2027", "", "", ""],
            ["Дом", "", "Проверка № 2", "", "09.06.2027", "", "", ""],
            ["Дом", "", "Проверка № 3", "", "с 10.06.2027 по 12.06.2027 после уведомления", "", "", ""],
        ]
        included, undated = registry.checks_in_period(rows, registry.periods("month", 2027)[5])
        self.assertEqual(included, rows)
        self.assertEqual(undated, 0)

    def test_only_unique_confirmed_registration_and_own_assignments_are_used(self):
        inspector = "Воробьёв Виктор Сергеевич"
        with tempfile.TemporaryDirectory() as temp:
            with mock.patch.object(employee_registry, "DATABASE", Path(temp) / "employees.sqlite3"):
                employee_registry.replace_roster(inspector + "\nВоробьёв Виктор Андреевич")
                employee_registry.save_registration("42", inspector)
                self.assertEqual(registry.confirmed_name("42"), inspector)
                self.assertIsNone(registry.confirmed_name("43"))
                client = mock.Mock()
                client.list_rows.side_effect = [[
                    {"Название объекта": "Свой объект", registry.INSPECTOR_COLUMN: "ВОРОБЬЕВ  Виктор Сергеевич",
                     "Организация": [{"row_id": "org1", "display_value": "ОГРН"}]},
                    {"Название объекта": "Чужой объект", registry.INSPECTOR_COLUMN: "Воробьёв Виктор Андреевич"},
                ], [{"_id": "org1", "Название": "ООО Пример"}]]
                objects = registry.load_objects(client, inspector)
                self.assertEqual([obj.name for obj in objects], ["Свой объект"])
                self.assertEqual(objects[0].organization, "ООО Пример")
                employee_registry.replace_roster(inspector + "\nВоробьев Виктор Сергеевич")
                self.assertIsNone(registry.confirmed_name("42"))

    def test_separates_trigger_date_from_inspection_period_and_keeps_unknown_dates_flagged(self):
        xml = ElementTree.Element("html")
        page = ElementTree.SubElement(xml, "page", {"height": "842"})

        def word(x, y, value):
            element = ElementTree.SubElement(page, "word", {"xMin": str(x), "yMin": str(y), "xMax": str(x + len(value) * 3)})
            element.text = value

        for x, y, value in [
            (60, 200, "№"), (320, 200, "Срок"), (370, 200, "Срок,"), (419, 200, "Документы,"),
            (370, 210, "течение"), (360, 250, "контрольное"),
            (61, 410, "1."), (315, 410, "15.06.2026"), (365, 410, "10"), (375, 410, "рабочих"), (378, 422, "дней"),
            (61, 480, "2."), (317, 480, "21.07.2026"),
        ]:
            word(x, y, value)
        document = ElementTree.tostring(xml)
        program = registry.Program("Программа.pdf", "https://ditable.yanao.ru/workspace/asset/program.pdf")
        obj = registry.InspectorObject("Тестовый объект", "Организация", "", (program,))
        with mock.patch.object(registry, "program_layout", return_value=document):
            rows = registry.check_rows(mock.Mock(), [obj])
        self.assertEqual(rows[1][2:5], ["Проверка № 1", "15.06.2026", "10 рабочих дней"])
        self.assertEqual(rows[2][2:5], ["Проверка № 2", "21.07.2026", ""])
        self.assertIn("Требует проверки", rows[2][-1])
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "checks.xlsx"
            write_xlsx(path, rows, column_widths=[60] * len(registry.CHECK_HEADERS), hyperlink_column=7)
            with ZipFile(path) as xlsx:
                sheet = ElementTree.fromstring(xlsx.read("xl/worksheets/sheet1.xml"))
                links = ElementTree.fromstring(xlsx.read("xl/worksheets/_rels/sheet1.xml.rels"))
                self.assertEqual([link.attrib["ref"] for link in sheet.findall(".//{*}hyperlink")], ["G2", "G3"])
                self.assertEqual([link.attrib["Target"] for link in links], [program.url, program.url])
