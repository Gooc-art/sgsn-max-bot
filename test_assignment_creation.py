import os
import unittest
from datetime import date
from unittest.mock import Mock, call, patch

import assignment_creation as creation
import assignments
import ditable


class AssignmentCreationTests(unittest.TestCase):
    def setUp(self):
        roles = patch.dict(os.environ, {
            "SGSN_ASSIGNMENTS_MANAGER_IDS": "10",
            "SGSN_ASSIGNMENTS_SERVICE_MANAGER_IDS": "20",
        })
        roles.start()
        self.addCleanup(roles.stop)
        clock = patch.object(creation, "_today", return_value=date(2027, 1, 10))
        self.today = clock.start()
        self.addCleanup(clock.stop)
        self.staff = [
            {"_id": "manager", "ФИО": "Руководитель", assignments.MAX_ID: "10", "Управление": ["a"]},
            {"_id": "service", "ФИО": "Руководитель службы", assignments.MAX_ID: "20", "Управление": ["b"]},
            {"_id": "worker", "ФИО": "Сотрудник А", assignments.MAX_ID: "30", "Управление": ["a"]},
            {"_id": "child", "ФИО": "Сотрудник Б", "Управление": [{"row_id": "aa"}]},
            {"_id": "other", "ФИО": "Сотрудник В", "Управление": ["b"]},
        ]
        tables = {
            assignments.EMPLOYEES: self.staff,
            assignments.UNITS: [
                {"_id": "a", "Название": "Округ"},
                {"_id": "aa", "Название": "Округ / Отдел учёта"},
                {"_id": "b", "Название": "Округ 2"},
            ],
        }
        self.client = Mock(spec=ditable.Ditable)
        self.client.list_rows.side_effect = tables.__getitem__
        self.client.append_linked_row.side_effect = ["task-1", "report-1"]
        self.user_id = "10"
        self.draft = None

    def step(self, action, text=""):
        message, rows, self.draft = creation.response(self.client, self.user_id, action, text, self.draft)
        self.actions = [payload for row in rows for _, payload in row]
        self.labels = [label for row in rows for label, _ in row]
        return message

    def enter(self, text):
        return self.step("assignments:new:input", text)

    def pick(self):
        self.step("assignments:new")
        self.step("assignments:new:employee:child")

    def fill(self, due="15.01.2027"):
        self.pick()
        self.enter("Подготовить справку")
        self.enter(due)
        self.enter("Справка за месяц")

    def test_only_explicit_managers_with_one_employee_identity(self):
        self.user_id = "30"
        with self.assertRaises(PermissionError):
            self.step("assignments:new")
        self.user_id = "10"
        self.staff.append({"_id": "duplicate", assignments.MAX_ID: "10"})
        with self.assertRaises(PermissionError):
            self.step("assignments:new")
        self.client.append_linked_row.assert_not_called()

    def test_scoped_picker_and_forged_callbacks(self):
        self.step("assignments:new")
        self.assertIn("assignments:new:employee:worker", self.actions)
        self.assertIn("assignments:new:employee:child", self.actions)
        for employee in ("manager", "service", "other", "unknown"):
            action = f"assignments:new:employee:{employee}"
            self.assertNotIn(action, self.actions)
            with self.assertRaises(PermissionError):
                self.step(action)
        self.user_id = "20"
        self.step("assignments:new")
        self.assertIn("assignments:new:employee:other", self.actions)
        self.assertIn("assignments:new:employee:worker", self.actions)
        self.assertNotIn("assignments:new:employee:service", self.actions)
        self.client.append_linked_row.assert_not_called()

    def test_manager_without_unique_unit_cannot_browse_staff(self):
        self.staff[0]["Управление"] = ["a", "b"]
        self.assertIn("Нет сотрудников", self.step("assignments:new"))
        self.assertEqual(self.actions, ["assignment_control"])
        self.assertIsNone(self.draft)

    def test_search_and_pagination_preserve_scope(self):
        self.staff.extend({"_id": f"extra{i}", "ФИО": f"Тест {i}", "Управление": ["aa"]} for i in range(7))
        self.assertIn("1/2", self.step("assignments:new"))
        self.assertIn("1/2", self.enter("  ОТДЕЛ учета "))
        self.assertIn("2/2", self.step("assignments:new:page:1"))
        self.assertIn("assignments:new:employee:extra6", self.actions)
        self.assertIn("assignments:new:page:0", self.actions)
        self.assertIn("не найдено", self.enter("Сотрудник В"))
        self.assertFalse(any("Сотрудник В" in label for label in self.labels))
        self.step("assignments:new:clear")
        self.assertIn("assignments:new:employee:worker", self.actions)

    def test_dates_text_limits_and_back(self):
        self.pick()
        for title in (" ", "x" * 201, "две\nстроки"):
            self.enter(title)
            self.assertEqual(self.draft.step, "title")
        self.enter("Название")
        self.step("assignments:new:back")
        self.enter("Другое название")
        for due in ("09.01.2027", "31.02.2027", "завтра"):
            self.enter(due)
            self.assertEqual(self.draft.step, "due")
        self.enter("2027-01-15")
        for result in (" ", "x" * 1501):
            self.enter(result)
            self.assertEqual(self.draft.step, "expected")
        self.enter("Результат")
        for interim in ("09.01.2027", "15.01.2027", "16.01.2027", "завтра"):
            self.enter(interim)
            self.assertEqual(self.draft.step, "interim")
        self.assertIn("Другое название", self.enter("10.01.2027"))
        self.assertIn("assignment_control", self.actions)
        self.client.append_linked_row.assert_not_called()

    def test_confirm_once_and_link_interim_to_the_new_task(self):
        self.fill()
        preview = self.enter("12.01.2027")
        for value in ("Подготовить справку", "Сотрудник Б", "15.01.2027", "Справка за месяц", "12.01.2027"):
            self.assertIn(value, preview)
        confirm = self.actions[0]
        self.enter("Да")
        self.step("assignments:new:confirm:stale")
        self.client.append_linked_row.assert_not_called()
        submitted = self.draft
        self.assertIn("создано", self.step(confirm))
        self.assertIn("assignments:task:task-1", self.actions)
        self.assertIsNone(self.draft)
        self.step(confirm)
        self.draft = submitted
        self.step(confirm)
        self.assertEqual(self.client.append_linked_row.call_args_list, [
            call("Поручения", {
                "Поручение": "Подготовить справку", "Дата постановки": "2027-01-10",
                "Срок исполнения": "2027-01-15", "Ожидаемый результат": "Справка за месяц",
                "Состояние": "В работе", "Ход исполнения": "В работе",
            }, "Исполнитель", "Сотрудники", "child"),
            call("Отчёты", {
                "Название": "Промежуточный отчёт — Подготовить справку",
                "Вид": "Промежуточный", "Срок отчёта": "2027-01-12", "Проверка": "Ожидается",
            }, "Поручение", "Поручения", "task-1"),
        ])

    def test_skip_interim_does_not_create_final_report(self):
        self.fill()
        self.enter("11.01.2027")
        old = self.actions[0]
        self.step("assignments:new:back")
        self.step("assignments:new:skip")
        self.step(old)
        self.client.append_linked_row.assert_not_called()
        self.step(self.actions[0])
        self.client.append_linked_row.assert_called_once()

    def test_same_day_and_expired_confirmation(self):
        self.fill("10.01.2027")
        self.assertEqual(self.draft.step, "confirm")
        self.today.return_value = date(2027, 1, 11)
        self.step(self.actions[0])
        self.assertEqual(self.draft.step, "due")
        self.client.append_linked_row.assert_not_called()

    def test_permission_rechecked_on_write(self):
        self.fill()
        self.step("assignments:new:skip")
        confirm = self.actions[0]
        self.user_id = "20"
        with self.assertRaises(PermissionError):
            self.step(confirm)
        self.user_id = "10"
        with patch.dict(os.environ, {"SGSN_ASSIGNMENTS_MANAGER_IDS": ""}), self.assertRaises(PermissionError):
            self.step(confirm)
        self.staff[3]["Управление"] = ["b"]
        with self.assertRaises(PermissionError):
            self.step(confirm)
        self.client.append_linked_row.assert_not_called()

    def test_uncertain_task_write_stops_before_report(self):
        self.fill()
        self.enter("12.01.2027")
        self.client.append_linked_row.side_effect = ditable.LinkedRowUncertain("task-1")
        self.assertIn("Проверь ДИТейбл", self.step(self.actions[0]))
        self.assertIsNone(self.draft)
        self.client.append_linked_row.assert_called_once()

    def test_failed_task_write_does_not_disclose_error_or_create_report(self):
        self.fill()
        self.enter("12.01.2027")
        self.client.append_linked_row.side_effect = RuntimeError("internal detail")
        with patch("sys.stderr") as stderr:
            message = self.step(self.actions[0])
        self.assertIn("Не удалось создать поручение", message)
        self.assertNotIn("internal detail", message + str(stderr.write.call_args_list))
        self.assertIsNone(self.draft)
        self.client.append_linked_row.assert_called_once()

    def test_partial_success_preserves_task_and_does_not_offer_resubmission(self):
        self.fill()
        self.enter("12.01.2027")
        self.client.append_linked_row.side_effect = ["task-1", TimeoutError()]
        with patch("sys.stderr"):
            message = self.step(self.actions[0])
        self.assertIn("Поручение создано", message)
        self.assertIn("Проверь таблицу «Отчёты»", message)
        self.assertIn("assignments:task:task-1", self.actions)
        self.assertIsNone(self.draft)
        self.assertEqual(self.client.append_linked_row.call_count, 2)


if __name__ == "__main__":
    unittest.main()
