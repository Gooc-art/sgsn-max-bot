import tempfile
import unittest
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree
from zipfile import ZipFile

import employee_registry
import inspector_registry as registry
from sud_export import write_xlsx


class InspectorRegistryTest(unittest.TestCase):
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
