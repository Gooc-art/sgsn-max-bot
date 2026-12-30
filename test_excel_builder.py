import io
import queue
import tempfile
import unittest
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from unittest import mock

import excel_builder as excel
import max_bot as bot


@unittest.skipIf(excel.openpyxl is None, "Install the Excel dependencies to run workbook tests")
class ExcelBuilderTest(unittest.TestCase):
    today = date(2027, 2, 20)

    def test_file_builds_sorted_report_with_formula_like_text_and_chart(self):
        book = excel.openpyxl.Workbook()
        book.active.append(["ФИО", "Объект", "Статус"])
        book.active.append(["Яковлев А. А.", "Школа", "В работе"])
        book.active.append(["Белкин С. О.", "Дом", "В работе"])
        book.active.append(["Абрамов В. В.", "Вокзал", "Закрыто"])
        stream = io.BytesIO()
        book.save(stream)
        sheets = excel.read_book(stream.getvalue())
        plan = excel.make_plan("file", 'Нужны ФИО, объект. Отсортируй по фамилии. Где Статус = "В работе". Диаграмма по статусам.',
                               {"Sheet": sheets["Sheet"][0]}, None, self.today)
        sheets["Sheet"][2][1] = "=2+2"
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "report.xlsx"
            self.assertEqual(excel.write_report(path, plan, sheets["Sheet"], self.today), 2)
            result = excel.openpyxl.load_workbook(path)
            self.assertEqual(result["Таблица"]["A2"].value, "Белкин С. О.")
            self.assertEqual(result["Таблица"]["B2"].data_type, "s")
            self.assertEqual(result["Таблица"]["B2"].value, "=2+2")
            self.assertEqual(result["Таблица"].freeze_panes, "A2")
            self.assertEqual(result["Сводка"]["B6"].value, 2)
            self.assertEqual(len(result["Сводка"]._charts), 1)
            result.close()

    def test_template_gets_status_dropdown_and_can_be_revised(self):
        plan = excel.make_plan("blank", "Журнал выездов с выпадающим списком статусов", {}, None, self.today)
        revised = excel.make_plan("blank", 'Добавь столбец "Пробег"', {}, plan, self.today)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "report.xlsx"
            excel.write_report(path, revised, None, self.today)
            result = excel.openpyxl.load_workbook(path)
            self.assertEqual(result["Таблица"]["H1"].value, "Пробег")
            self.assertEqual(len(result["Таблица"].data_validations.dataValidation), 1)
            self.assertEqual(result["Списки"].sheet_state, "hidden")
            result.close()
        self.assertEqual(len(plan["columns"]), 7)

    def test_inspection_period_and_missing_field(self):
        catalog = {"Мои проверки": [*excel.inspector_registry.CHECK_HEADERS, "Инспектор"]}
        plan = excel.make_plan("checks", "Март. Нужны объект, инспектор, даты с–по.", catalog, None, self.today)
        self.assertEqual((plan["start"], plan["end"]), ("2027-03-01", "2027-03-31"))
        self.assertEqual(plan["columns"][-1]["source"], "Плановый срок проверки")
        with self.assertRaisesRegex(excel.ExcelError, "Адрес"):
            excel.make_plan("checks", "Март. Нужны объект, Адрес.", catalog, None, self.today)

    def test_private_bot_workflow_generates_and_retains_plan_for_revision(self):
        target = {"user_id": 42197, "chat_id": 7931, "_private_chat": True}
        jobs = queue.Queue()
        results = []

        def send(_target, paths, _caption, *, can_deliver):
            self.assertTrue(can_deliver())
            with zip_book(paths[0]) as workbook:
                results.append(list(workbook["Таблица"].values)[0])

        with (
            mock.patch.object(bot, "EXCEL_TOOLS_ENABLED", True),
            mock.patch.object(bot, "is_allowed", return_value=True),
            mock.patch.object(bot, "show_menu") as menu,
            mock.patch.object(bot.employee_registry, "chat_menu", return_value=None),
            mock.patch.object(bot, "ack_callback"),
            mock.patch.object(bot, "excel_queue", jobs),
            mock.patch.object(bot, "upload_and_send_files", side_effect=send),
        ):
            bot.handle(target, "", "excel_tools", "excel-tools-test")
            self.assertIn("Выберите источник", menu.call_args.args[1])
            bot.handle(target, "", "excel:blank", "excel-blank-test")
            for message in ('Столбцы: дата, объект, инспектор', 'Добавь столбец "Примечание"'):
                bot.handle(target, message)
                job = jobs.get_nowait()
                with mock.patch.object(jobs, "get", side_effect=[job, KeyboardInterrupt]):
                    with self.assertRaises(KeyboardInterrupt):
                        bot.excel_worker()
        self.assertEqual(results, [("дата", "объект", "инспектор"), ("дата", "объект", "инспектор", "Примечание")])


@contextmanager
def zip_book(path):
    book = excel.openpyxl.load_workbook(path, read_only=True)
    try:
        yield book
    finally:
        book.close()
