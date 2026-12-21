from __future__ import annotations

import os
import unittest
from dataclasses import replace
from datetime import date
from unittest.mock import Mock, patch

import assignment_files
import assignment_menu as menu
import assignment_reports as reports
import assignments as a
import max_bot as bot


def link(row_id):
    return [{"row_id": row_id}]


class AssignmentWorkflowTest(unittest.TestCase):
    def setUp(self):
        patches = [
            patch.dict(os.environ, {"SGSN_ASSIGNMENTS_DITABLE_API_TOKEN": "fixture",
                                    "SGSN_ASSIGNMENTS_MANAGER_IDS": "10",
                                    "SGSN_ASSIGNMENTS_SERVICE_MANAGER_IDS": "40",
                                    "SGSN_ASSIGNMENTS_DASHBOARD_ENABLED": "0"}),
            patch.object(reports, "today", return_value=date(2027, 2, 1)),
            patch.object(menu.creation, "_today", return_value=date(2027, 2, 1)),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        self.task = {"_id": "t1", "Поручение": "Проверка расчёта", "Исполнитель": link("person"),
                     "Состояние": a.ACTIVE, "Срок исполнения": "2027-02-10"}
        self.interim = {"_id": "r1", "Вид": a.INTERIM, "Поручение": link("t1"),
                        "Срок отчёта": "2027-01-31", "Проверка": a.WAITING}
        self.tables = {
            a.UNITS: [{"_id": "a", "Название": "Первое"}, {"_id": "b", "Название": "Первое / Отдел"},
                      {"_id": "c", "Название": "Второе"}],
            a.EMPLOYEES: [
                {"_id": "boss", "ФИО": "Руководитель", a.MAX_ID: "10", "Управление": link("a")},
                {"_id": "person", "ФИО": "Исполнитель", a.MAX_ID: "20", "Управление": link("b")},
                {"_id": "other", "ФИО": "Прочий", a.MAX_ID: "30", "Управление": link("c")},
                {"_id": "head", "ФИО": "Начальник", a.MAX_ID: "40"},
            ],
            a.TASKS: [self.task],
            a.REPORTS: [self.interim],
        }
        self.client = Mock()
        self.client.list_rows.side_effect = self.tables.__getitem__
        self.client.append_linked_row.side_effect = self.append
        self.client.update_rows.side_effect = self.update

    def append(self, table_name, values, field, target, row_id, *, additional_links=()):
        row = dict(values, _id=f"new{len(self.tables[table_name])}")
        row[field] = link(row_id)
        row.update({name: link(target_id) for name, _, target_id in additional_links})
        self.tables[table_name].append(row)
        return row["_id"]

    def update(self, table_name, updates):
        for change in updates:
            row = next(r for r in self.tables[table_name] if r["_id"] == change["row_id"])
            row.update(change["row"])

    def step(self, action, user="20", pending="", text="", files=()):
        req = menu.Request("assignments:" + action, text, pending, files)
        return bot.assignment_response(self.client, user, req)

    def send(self, kind, text):
        draft = self.step(kind + ":t1")[2]
        preview = self.step("input", pending=draft, text=text)[2]
        return self.step("confirm:" + preview.nonce, pending=preview)[0]

    def decide(self, report_id, decision, text=""):
        rows = self.step("report:" + report_id, "10")[1]
        action = next(value for row in rows for _, value in row if value.startswith("assignments:" + decision))
        draft = self.step(action.removeprefix("assignments:"), "10")[2]
        if text:
            draft = self.step("input", "10", draft, text)[2]
        return self.step("confirm:" + draft.nonce, "10", draft)[0]

    def test_interim_revision_resubmit_then_final_close(self):
        self.assertIn("на проверку", self.send("interim", "Подготовлен проект"))
        self.client.append_linked_row.assert_not_called()
        self.assertEqual(self.interim["Дата сдачи"], "2027-02-01")
        self.assertEqual(self.task[a.PROGRESS], a.READY)
        with self.assertRaises(reports.WorkflowError):
            self.step("interim:t1")
        self.assertIn("доработку", self.decide("r1", "return", "Исправить дату"))
        self.assertEqual(self.interim["Проверил"], "Руководитель")
        self.assertIn("Исправить дату", self.step("report:r1")[0])
        self.assertIn("Проверка расчёта", str(self.step("revision")[1]))
        self.send("interim", "Дата исправлена")
        self.assertIn("остаётся в работе", self.decide("r1", "accept"))
        self.assertEqual(self.interim["Проверка"], a.ACCEPTED)
        self.assertEqual(self.task["Состояние"], a.ACTIVE)
        self.assertEqual(self.task[a.PROGRESS], a.ACTIVE)
        self.send("final", "Готово")
        final = self.tables[a.REPORTS][1]
        self.assertEqual(final["Срок отчёта"], self.task["Срок исполнения"])
        self.assertEqual(final["Поручение"], link("t1"))
        self.assertIn("закрыто", self.decide(final["_id"], "accept"))
        self.assertEqual(self.task["Состояние"], a.CLOSED)
        self.assertIn("Проверка расчёта", str(self.step("archive")[1]))
        self.assertNotIn("Исполнить", str(self.step("task:t1")[1]))
        with self.assertRaises(PermissionError):
            self.send("final", "Повтор")

    def group_fixture(self, mode, second_role="Исполнитель"):
        settings = patch.dict(os.environ, {"SGSN_ASSIGNMENTS_GROUPS_ENABLED": "1",
                                           "SGSN_ASSIGNMENTS_REPORTER_TARGET": "employee"})
        settings.start()
        self.addCleanup(settings.stop)
        self.task[a.REPORT_MODE] = mode
        self.tables[a.EMPLOYEES].append({"_id": "second", "ФИО": "Второй", a.MAX_ID: "21", "Управление": link("b")})
        self.tables[a.PARTICIPANTS] = [
            {"_id": "p1", "Поручение": link("t1"), "Сотрудник": link("person"), "Роль": "Исполнитель"},
            {"_id": "p2", "Поручение": link("t1"), "Сотрудник": link("second"), "Роль": second_role},
        ]
        self.tables[a.REPORTS].clear()

    def group_submit(self, user_id, value, action="final"):
        draft = self.step(f"{action}:t1", user_id)[2]
        preview = self.step("input", user_id, draft, value)[2]
        self.step("confirm:" + preview.nonce, user_id, preview)
        return self.tables[a.REPORTS][-1]

    def test_group_one_task_in_each_list_and_accepts_all_equal_executors_before_closure(self):
        self.group_fixture(a.INDIVIDUAL)
        for user_id in ("20", "21"):
            self.assertIn("· 1", self.step("mine", user_id)[0])
        self.assertIn("пока нет", self.step("mine", "30")[0])
        first = self.group_submit("20", "Первая часть")
        self.assertEqual(first[reports.SCOPE], reports.PERSONAL)
        self.assertEqual(first[reports.PARTICIPANT_LINK], link("p1"))
        with self.assertRaises(PermissionError):
            self.step("report:" + first["_id"], "21")
        self.assertIn("остаётся в работе", self.decide(first["_id"], "accept"))
        self.assertEqual(self.task["Состояние"], a.ACTIVE)
        second = self.group_submit("21", "Вторая часть")
        self.decide(second["_id"], "return", "Уточнить")
        self.step("save:t1", "21", text="Готовлю уточнение")
        self.assertEqual(self.tables[a.PARTICIPANTS][1][a.PARTICIPANT_COMMENT], "Готовлю уточнение")
        self.group_submit("21", "Исправлено")
        self.assertEqual(len(self.tables[a.REPORTS]), 2)
        self.assertIn("закрыто", self.decide(second["_id"], "accept"))
        self.assertEqual(self.task["Состояние"], a.CLOSED)

    def test_secretary_can_publish_multiple_executors_without_permission_to_review(self):
        self.group_fixture(a.INDIVIDUAL)
        self.tables[a.EMPLOYEES].append({"_id": "secretary", "ФИО": "Секретарь", a.MAX_ID: "50"})
        with patch.dict(os.environ, {"SGSN_ASSIGNMENTS_SECRETARY_IDS": "50"}):
            start = self.step("new", "50")[2]
            person = self.step("new:employee:person", "50", start)[2]
            selected = self.step("new:role:executor", "50", person)[2]
            second = self.step("new:employee:second", "50", selected)[2]
            team = self.step("new:role:executor", "50", second)[2]
            mode = self.step("new:team_done", "50", team)[2]
            reviewer = self.step("new:individual", "50", mode)[2]
            _, choices, reviewer = self.step("new:input", "50", reviewer, "Руковод")
            self.assertIn("Руководитель", repr(choices))
            draft = self.step("new:reviewer:10", "50", reviewer)[2]
            for value in ("Проверить два объекта", "05.02.2027", "Два акта"):
                draft = self.step("new:input", "50", draft, value)[2]
            draft = self.step("new:skip", "50", draft)[2]
            reply = self.step("new:confirm:" + draft.confirmation, "50", draft)[0]
            self.assertIn("опубликовано", reply)
            _, own = a.load(self.client, "50")
            task = next(item for item in own if item.id == "new1")
            self.assertEqual(len(task.participants), 2)
            self.assertFalse(a.load(self.client, "50")[0].can_review(task))
            self.assertTrue(a.load(self.client, "10")[0].can_review(task))

    def test_group_shared_only_designated_executor_sends_the_common_report(self):
        self.group_fixture(a.SHARED)
        self.task[a.REPORTER] = link("person")
        material = self.group_submit("21", "Вторая часть")
        self.assertEqual(material[reports.SCOPE], reports.MATERIALS)
        self.assertIn("Вторая часть", self.step("report:" + material["_id"], "20")[0])
        self.assertIn("остаётся в работе", self.decide(material["_id"], "accept"))
        shared = self.group_submit("20", "Итог")
        self.assertEqual(shared[reports.SCOPE], reports.SHARED)
        self.assertIn("Итог", self.step("report:" + shared["_id"], "21")[0])
        self.assertIn("закрыто", self.decide(shared["_id"], "accept"))

    def test_group_duplicate_or_unlinked_common_author_blocks_submission(self):
        self.group_fixture(a.SHARED, a.COEXECUTOR)
        self.task[a.REPORTER] = link("other")
        with self.assertRaises(reports.WorkflowError):
            self.step("final:t1", "21")
        self.task[a.REPORTER] = link("person")
        self.tables[a.PARTICIPANTS].append(dict(self.tables[a.PARTICIPANTS][0], _id="duplicate"))
        with self.assertRaises(reports.WorkflowError):
            self.step("final:t1")
        self.client.append_linked_row.assert_not_called()

    def test_scheduled_report_deadline_and_task_deadline_are_distinct(self):
        self.assertIn("Срок поручения прошёл — 0", self.step("dashboard")[0])
        self.assertIn("Просрочено промежуточных — 1", self.step("dashboard")[0])
        self.assertIn("31.01.2027 · отчёт", str(self.step("late")[1]))
        self.interim["Срок отчёта"] = "2027-02-01"
        self.assertIn("пока нет", self.step("late")[0])
        self.assertIn("01.02.2027", str(self.step("soon")[1]))
        self.task["Срок исполнения"] = "2027-01-30"
        self.assertIn("Срок поручения прошёл — 1", self.step("dashboard")[0])
        self.assertIn("Просрочено промежуточных — 0", self.step("dashboard")[0])
        self.task["Состояние"] = a.CANCELLED
        self.assertIn("пока нет", self.step("late")[0])

    def test_file_and_link_saved_only_after_confirmation(self):
        file = {"filename": "Отчёт.pdf", "payload": {"url": "https://cdn.max.ru/doc"}}
        url = "https://example.org/doc/2027"
        draft = self.step("final:t1")[2]
        with patch.object(assignment_files, "upload", return_value={"name": "Отчёт.pdf"}) as upload:
            draft = self.step("input", pending=draft, text="Подготовлено")[2]
            draft = self.step("input", pending=draft, text=url)[2]
            draft = self.step("input", pending=draft, files=(file,))[2]
            self.step("confirm:stale", pending=draft)
            upload.assert_not_called()
            self.client.append_linked_row.assert_not_called()
            self.step("confirm:" + draft.nonce, pending=draft)
            upload.assert_called_once()
        row = self.tables[a.REPORTS][-1]
        self.assertEqual(row["Ссылка РСЭД"], url)
        self.assertEqual(row["Файлы"], [{"name": "Отчёт.pdf"}])
        self.assertEqual(row["Результат"], "Подготовлено")
        with self.assertRaises(reports.WorkflowError):
            self.step("confirm:" + draft.nonce, pending=draft)
        self.assertEqual(self.client.append_linked_row.call_count, 1)

    def test_access_rechecked_before_writes_and_draft_owner_verified(self):
        draft = replace(self.step("interim:t1")[2], text="Готово")
        with self.assertRaises(PermissionError):
            reports.save(self.client, "10", draft, "")
        self.task["Исполнитель"] = link("other")
        with self.assertRaises(PermissionError):
            reports.save(self.client, "20", draft, "")
        with self.assertRaises(PermissionError):
            self.step("report:r1", "10")
        self.assertNotIn("Проверка расчёта", str(self.step("team", "10")))
        self.assertIn("Проверка расчёта", str(self.step("team", "40")))
        self.tables[a.REPORTS][0]["Поручение"] += link("other-task")
        with self.assertRaises(PermissionError):
            self.step("report:r1", "40")
        self.client.update_rows.assert_not_called()

    def test_manager_cannot_approve_own_or_changed_report(self):
        self.interim["Проверка"] = a.PENDING
        self.assertNotIn("Принять", str(self.step("report:r1")[1]))
        data = reports.overview(self.client, "10")
        version = data.report("r1").version
        draft = reports.review(data, "10", "r1", version, a.ACCEPTED)
        self.interim["Результат"] = "Исправленный вариант"
        with self.assertRaises(reports.WorkflowError):
            reports.save(self.client, "10", draft, "")
        self.task["Исполнитель"] = link("boss")
        with self.assertRaises(PermissionError):
            self.step(f"accept:r1:{version}", "10")
        self.client.update_rows.assert_not_called()

    def test_partial_close_retries_decision_without_changing_original_reviewer(self):
        self.interim.update({"Проверка": a.PENDING, "Вид": a.FINAL})
        def fail_task(table, updates):
            if table == a.TASKS:
                raise TimeoutError
            self.update(table, updates)
        self.client.update_rows.side_effect = fail_task
        self.assertIn("не подтверждено", self.decide("r1", "accept"))
        self.assertEqual(self.interim["Проверка"], a.ACCEPTED)
        self.assertEqual(self.task["Состояние"], a.ACTIVE)
        self.client.update_rows.side_effect = self.update
        self.client.update_rows.reset_mock()
        self.assertIn("закрыто", self.decide("r1", "accept"))
        self.client.update_rows.assert_called_once_with(a.TASKS, [{"row_id": "t1", "row": {"Состояние": a.CLOSED}}])

    def test_unconfirmed_decision_never_closes_task(self):
        self.interim.update({"Проверка": a.PENDING, "Вид": a.FINAL})
        self.client.update_rows.side_effect = None
        with self.assertRaises(bot.ditable.LinkedRowUncertain):
            self.decide("r1", "accept")
        self.assertEqual(self.task["Состояние"], a.ACTIVE)
        self.assertEqual(self.client.update_rows.call_count, 1)

    def test_menu_handle_through_queue_preserves_input_and_cancels_drafts(self):
        target = {"user_id": 20, "chat_id": 1001, "_private_chat": True}
        session = bot.Session()
        with (patch.dict(bot.sessions, {"1001": session}, clear=True), patch.dict(bot.processed_callbacks, clear=True),
              patch.object(bot, "safe_ack_callback"), patch.object(bot, "safe_show_menu"),
              patch.object(bot, "show_menu"), patch.object(bot, "is_allowed", return_value=True),
              patch.object(bot, "handle_employee_registry", return_value=False),
              patch.object(bot.ditable, "Ditable", return_value=self.client),
              patch.object(bot, "assignment_queue") as work):
            def event(payload, callback, text=""):
                bot.handle(target, text, payload, callback)
                request = work.put_nowait.call_args.args[0]
                bot.run_assignment_request(*request)
                session.assignment_request = None
            event("assignments:interim:t1", "1")
            event("", "", "Результат проверки")
            self.assertEqual(session.assignment_pending.text, "Результат проверки")
            old = session.assignment_pending.nonce
            bot.handle(target, "", "main", "2")
            self.assertFalse(session.assignment_pending)
            event("assignments:confirm:" + old, "3")
            self.client.update_rows.assert_not_called()
            event("assignments:interim:t1", "4")
            event("", "", "Всё выполнено")
            event("assignments:confirm:" + session.assignment_pending.nonce, "5")
            self.assertEqual(self.interim["Результат"], "Всё выполнено")
            self.assertFalse(session.assignment_pending)

    def test_manager_can_create_and_assignee_can_read_scheduled_report(self):
        self.assertNotIn("Дать поручение", str(menu.control_buttons("20")))
        self.assertIn("Дать поручение", str(menu.control_buttons("10")))
        draft = self.step("new", "10")[2]
        draft = self.step("new:employee:person", "10", draft)[2]
        for text in ["Новая задача", "15.02.2027", "Акт", "03.02.2027"]:
            draft = self.step("new:input", "10", draft, text)[2]
        self.step("new:confirm:" + draft.confirmation, "10", draft)
        message, buttons, _ = self.step("task:new1")
        self.assertIn("Новая задача", message)
        self.assertIn("03.02.2027", str(buttons))
        self.assertIn("Исполнить промежуточно", str(buttons))
        self.assertNotIn("Исполнить промежуточно", str(self.step("task:new1", "10")[1]))
