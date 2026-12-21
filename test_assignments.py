import base64
import json
import os
import unittest
from datetime import date
from unittest.mock import Mock, patch

import assignments as a
import max_bot
import okr_storage


def link(row_id):
    return [{"row_id": row_id}]


class AssignmentTest(unittest.TestCase):
    def setUp(self):
        self.settings = patch.dict(os.environ, {
            "SGSN_ASSIGNMENTS_MANAGER_IDS": "100", "SGSN_ASSIGNMENTS_SERVICE_MANAGER_IDS": "300",
        })
        self.settings.start()
        self.addCleanup(self.settings.stop)
        self.rows = {
            a.REPORTS: [],
            a.EMPLOYEES: [
                {"_id": "manager", "ФИО": "Руководитель", "Управление": link("north"), "Идентификатор МАКС": "100"},
                {"_id": "inspector", "ФИО": "Инспектор", "Управление": link("sub"), "Идентификатор МАКС": "101"},
                {"_id": "outsider", "ФИО": "Другой сотрудник", "Управление": link("south"), "Идентификатор МАКС": "200"},
                {"_id": "chief", "ФИО": "Руководитель службы", "Идентификатор МАКС": "300"},
            ],
            a.UNITS: [
                {"_id": "north", "Название": "Первое управление"},
                {"_id": "sub", "Название": "Первое управление / Отдел"},
                {"_id": "south", "Название": "Второе управление"},
            ],
            a.TASKS: [
                {"_id": "one", "Поручение": "Проверить документ", "Исполнитель": link("inspector"),
                 "Состояние": a.ACTIVE, "Срок исполнения": "2026-12-19", "Ожидаемый результат": {"text": "Заключение"}},
                {"_id": "two", "Поручение": "Другой отдел", "Исполнитель": link("outsider"), "Состояние": a.ACTIVE},
                {"_id": "closed", "Поручение": "Уже закрыто", "Исполнитель": link("inspector"), "Состояние": a.CLOSED},
            ],
        }
        self.client = Mock()
        self.client.list_rows.side_effect = self.rows.__getitem__

    def test_scopes_and_due_date(self):
        _, mine = a.load(self.client, "101")
        self.assertEqual([task.id for task in mine], ["one", "closed"])
        self.assertEqual(mine[0].expected, "Заключение")
        self.assertFalse(mine[0].overdue(date(2026, 12, 19)))
        self.assertTrue(mine[0].overdue(date(2026, 12, 20)))
        manager, division = a.load(self.client, "100")
        self.assertEqual([task.id for task in division], ["one", "closed"])
        self.assertFalse(manager.can_edit(division[0]))
        _, service = a.load(self.client, "300")
        self.assertEqual({task.id for task in service}, {"one", "two", "closed"})

    def test_unknown_and_duplicate_ids_fail_closed(self):
        with self.assertRaises(PermissionError):
            a.load(self.client, "999")
        self.rows[a.EMPLOYEES][2]["Идентификатор МАКС"] = "101"
        with self.assertRaises(PermissionError):
            a.load(self.client, "101")

    def test_registration_fills_only_empty_unique_employee_rows_for_admitted_users(self):
        self.rows[a.EMPLOYEES] += [
            {"_id": "new", "ФИО": "Алёна  Соколова Ивановна"},
            {"_id": "existing", "ФИО": "Занятая строка", a.MAX_ID: "400"},
            {"_id": "duplicate-a", "ФИО": "Два совпадения"},
            {"_id": "duplicate-b", "ФИО": "Два совпадения"},
            {"_id": "used-id", "ФИО": "Другая строка"},
            {"_id": "unapproved", "ФИО": "Новый сотрудник"},
        ]
        registrations = [[name, user_id, "Совпало по ФИО"] for name, user_id in (
            ("Алена Соколова Ивановна", "500"), ("Занятая строка", "501"), ("Два совпадения", "502"),
            ("Другая строка", "101"), ("Новый сотрудник", "503"),
        )]
        self.assertEqual(a.sync_employee_ids(self.client, registrations, {"500", "501", "502", "101"}), 1)
        self.client.update_rows.assert_called_once_with(a.EMPLOYEES, [{"row_id": "new", "row": {a.MAX_ID: "500"}}])
        next(row for row in self.rows[a.EMPLOYEES] if row["_id"] == "new")[a.MAX_ID] = "500"
        self.client.update_rows.reset_mock()
        self.assertEqual(a.sync_employee_ids(self.client, registrations, {"500", "501", "502", "101"}), 0)
        self.client.update_rows.assert_not_called()

    def test_write_only_own_active_assignment_and_use_existing_row(self):
        for user, task in [("100", "one"), ("101", "two"), ("101", "closed")]:
            with self.assertRaises(PermissionError):
                a.change(self.client, user, task, a.PROGRESS, a.READY)
        self.client.update_rows.assert_not_called()
        updated = a.change(self.client, "101", "one", a.PROGRESS, a.READY)
        self.assertEqual(updated.progress, a.READY)
        self.assertEqual(updated.state, a.ACTIVE)
        self.client.update_rows.assert_called_once_with(a.TASKS, [{"row_id": "one", "row": {a.PROGRESS: a.READY}}])

    def test_bot_comment_saves_into_ditable(self):
        message, buttons, comment_id = max_bot.assignment_response(
            self.client, "101", max_bot.AssignmentRequest("assignments:comment:one", ""),
        )
        self.assertIn("комментарий", message)
        self.assertEqual(comment_id, "one")
        self.assertEqual(buttons[0][0][1], "assignments:task:one")
        message, _, comment_id = max_bot.assignment_response(
            self.client, "101", max_bot.AssignmentRequest("assignments:save:one", "Документ готов"),
        )
        self.assertIn("Сохранено в ДИТейбле", message)
        self.assertFalse(comment_id)
        self.client.update_rows.assert_called_once_with(
            a.TASKS, [{"row_id": "one", "row": {a.COMMENT: "Документ готов"}}],
        )

    def test_dashboard_link_is_private_and_contains_only_scoped_data(self):
        _, tasks = a.load(self.client, "101")
        storage = okr_storage.Storage(a.PRIVATE_BUCKET, "A" * 40, "fixture-secret")
        with (patch.object(okr_storage, "configured_storage", return_value=storage),
              patch.object(okr_storage, "put_snapshot") as upload):
            launch = a.dashboard_launch("101", "fixture-bot", tasks)
        token = launch.removeprefix(a.LAUNCH_PREFIX)
        alias, query = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)).decode().split("?", 1)
        private_object, snapshot, *_ = upload.call_args.args
        self.assertLessEqual(len(launch), 512)
        self.assertEqual(private_object.object_key, f"assignments/{alias}.json")
        self.assertEqual(private_object.bucket, a.PRIVATE_BUCKET)
        self.assertIn("X-Amz-Expires=180", query)
        self.assertNotIn("fixture-secret", query)
        self.assertEqual([task["title"] for task in snapshot["tasks"]], ["Проверить документ", "Уже закрыто"])
        self.assertNotIn("employee_id", json.dumps(snapshot))
