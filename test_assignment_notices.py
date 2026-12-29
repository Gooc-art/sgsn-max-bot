from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

import assignment_notices as n
import assignment_reports as r
import assignments as a
import max_bot as bot


def link(row):
    return [{"row_id": row}]


class AssignmentNoticesTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        for setting in (
            patch.object(n.employee_registry, "DATABASE", Path(temp.name) / "notices.db"),
            patch.dict(os.environ, {"SGSN_ASSIGNMENTS_GROUPS_ENABLED": "1",
                                    "SGSN_ASSIGNMENTS_REPORTER_TARGET": "employee",
                                    "SGSN_ASSIGNMENTS_MANAGER_IDS": "30",
                                    "SGSN_ASSIGNMENTS_SERVICE_MANAGER_IDS": ""}),
        ):
            setting.start()
            self.addCleanup(setting.stop)
        self.task = {"_id": "t1", "Поручение": "Проверка", "Срок исполнения": "2027-01-22",
                     "Состояние": a.ACTIVE, a.REPORT_MODE: a.SHARED, a.REPORTER: link("e1")}
        self.rows = {
            a.EMPLOYEES: [
                {"_id": "e1", "ФИО": "Один", a.MAX_ID: "10", "Управление": link("u")},
                {"_id": "e2", "ФИО": "Два", a.MAX_ID: "20", "Управление": link("u")},
                {"_id": "e3", "ФИО": "Проверяющий", a.MAX_ID: "30", "Управление": link("u")},
            ],
            a.UNITS: [{"_id": "u", "Название": "Первое"}],
            a.TASKS: [self.task],
            a.PARTICIPANTS: [
                {"_id": "p1", "Поручение": link("t1"), "Сотрудник": link("e1"), "Роль": "Исполнитель"},
                {"_id": "p2", "Поручение": link("t1"), "Сотрудник": link("e2"), "Роль": "Исполнитель"},
            ],
            a.REPORTS: [],
        }
        self.client = Mock(base_uuid="fixture")
        self.client.list_rows.side_effect = self.rows.__getitem__
        self.send = Mock(return_value={"message": {"body": {"mid": "m"}}})
        self.allowed = {"10", "20", "30"}
        self.now = datetime(2027, 1, 21, 14, tzinfo=a.TIMEZONE)

    def send_all(self):
        n.deliver(self.client, self.allowed, lambda target: target["user_id"] in self.allowed,
                  self.send, self.now)

    def test_explicit_publish_deduplicates_and_only_updates_changed_person(self):
        self.send_all()
        self.send.assert_not_called()
        self.task[a.PUBLICATION] = a.PUBLISHED
        self.send_all()
        self.assertEqual(self.send.call_count, 2)
        messages = {call.args[0]["user_id"]: call.args[1] for call in self.send.call_args_list}
        self.assertIn("Сдайте общий отчёт", messages["10"])
        self.assertIn("Передайте материалы", messages["20"])
        n.recover()
        self.send.reset_mock()
        self.send_all()
        self.send.assert_not_called()
        self.rows[a.PARTICIPANTS][1]["Срок участника"] = "2027-01-23"
        self.send_all()
        self.send.assert_called_once()
        self.assertEqual(self.send.call_args.args[0], {"user_id": "20"})
        self.assertIn("Поручение изменилось", self.send.call_args.args[1])
        self.assertIn("23.01.2027", self.send.call_args.args[1])
        self.assertIn("Прежний срок — 22.01.2027", self.send.call_args.args[1])

    def test_report_and_decision_are_routed_only_to_reviewer_and_author(self):
        self.task[a.PUBLICATION] = a.PUBLISHED
        self.task[a.REVIEWER] = "30"
        self.send_all()
        self.send.reset_mock()
        report = {"_id": "r1", "Поручение": link("t1"), r.PARTICIPANT_LINK: link("p1"),
                  r.SCOPE: r.SHARED, "Вид": a.FINAL, "Проверка": a.PENDING}
        self.rows[a.REPORTS] = [report]
        self.send_all()
        self.assertEqual([x.args[0]["user_id"] for x in self.send.call_args_list], ["30"])
        self.assertIn("assignment_notice:report:r1", repr(self.send.call_args))
        self.send.reset_mock()
        report.update({"Проверка": a.REVISION, "Замечание": {"text": "Исправьте дату"}})
        self.send_all()
        self.assertEqual([x.args[0]["user_id"] for x in self.send.call_args_list], ["10"])
        self.assertIn("Исправьте дату", self.send.call_args.args[1])
        self.send.reset_mock()
        report["Проверка"] = a.ACCEPTED
        self.task["Состояние"] = a.CLOSED
        self.send_all()
        self.assertEqual([x.args[0]["user_id"] for x in self.send.call_args_list], ["10", "20"])
        self.assertTrue(all("Поручение закрыто" in x.args[1] for x in self.send.call_args_list))

    def test_missing_or_revoked_id_and_incomplete_task_do_not_send(self):
        self.task[a.PUBLICATION] = a.PUBLISHED
        self.task.pop("Срок исполнения")
        self.send_all()
        self.send.assert_not_called()
        self.task["Срок исполнения"] = "2027-01-22"
        self.rows[a.EMPLOYEES][0][a.MAX_ID] = ""
        self.allowed.remove("20")
        self.send_all()
        self.send.assert_not_called()
        self.rows[a.EMPLOYEES][0][a.MAX_ID] = "10"
        self.send_all()
        self.assertEqual(self.send.call_count, 1)

    def test_ambiguous_send_is_visible_and_not_automatically_repeated(self):
        self.task[a.PUBLICATION] = a.PUBLISHED
        self.send.side_effect = TimeoutError
        self.send_all()
        self.assertEqual(self.send.call_count, 2)
        self.assertEqual(n.delivery_label("fixture", "t1", "e1", "10"), "Доставка не подтверждена")
        n.recover()
        self.send_all()
        self.assertEqual(self.send.call_count, 2)

    def test_morning_digest_is_sent_once_and_excludes_completed_parts(self):
        self.task[a.PUBLICATION] = a.PUBLISHED
        self.send_all()
        self.send.reset_mock()
        self.rows[a.PARTICIPANTS][0][a.PARTICIPANT_STATUS] = a.DONE
        self.now = self.now.replace(hour=9)
        self.send_all()
        self.send.assert_called_once()
        self.assertEqual(self.send.call_args.args[0], {"user_id": "20"})
        self.assertIn("Сроки поручений", self.send.call_args.args[1])
        self.send.reset_mock()
        self.send_all()
        self.send.assert_not_called()

    def test_notification_click_keeps_active_menu_and_still_requires_private_chat(self):
        with (patch.dict(bot.sessions, {"10": bot.Session(menu_message_id="current")}, clear=True),
              patch.object(bot, "is_allowed", return_value=True),
              patch.object(bot, "handle_employee_registry", return_value=False),
              patch.object(bot, "safe_ack_callback"), patch.object(bot, "send_text"),
              patch.object(bot, "assignment_queue") as work,
              patch.object(a, "configured_token", return_value="fixture")):
            bot.handle({"user_id": 10}, "", "assignment_notice:task:t1", "notice-test", "old-notice")
            self.assertEqual(work.put_nowait.call_args.args[0][2].action, "assignments:task:t1")
            self.assertEqual(bot.sessions["10"].menu_message_id, "current")
            work.reset_mock()
            bot.handle({"user_id": 10, "chat_id": 99}, "", "assignment_notice:report:r1", "notice-group-test", "another")
            work.put_nowait.assert_not_called()

    def test_receipt_replaces_only_the_same_report_in_the_same_chat(self):
        notice = n.Notice("decision:r1:e1", "t1", "e1", "Принят", "assignment_notice:report:r1", "Открыть")
        n.remember_message("fixture", "10", notice, "first")
        self.assertEqual(n.remember_message("fixture", "20", notice, "other-chat"), "")
        newer = n.Notice("decision:r2:e1", "t1", "e1", "Принят", "assignment_notice:report:r2", "Открыть")
        self.assertEqual(n.remember_message("fixture", "10", newer, "other-report"), "")
        self.assertEqual(n.remember_message("fixture", "10", notice, "current"), "first")
        self.assertEqual(n.remember_message("fixture", "10", notice, "current"), "")

    def test_open_only_removes_notice_after_card_is_displayed(self):
        for displayed in (True, False):
            with self.subTest(displayed=displayed):
                choice = bot.AssignmentRequest("assignments:report:r1", "", notice_message_id="notice")
                sess = bot.Session(menu_message_id="menu", assignment_request=choice)
                with (patch.object(bot, "is_allowed", return_value=True),
                      patch.object(bot, "assignment_response", return_value=("Карточка", [], "")),
                      patch.object(bot, "safe_show_menu", return_value=displayed),
                      patch.object(bot, "remove_or_resolve_message") as remove):
                    bot.run_assignment_request({"user_id": 10}, sess, choice)
                    if displayed:
                        remove.assert_called_once_with("notice", "Карточка открыта.")
                    else:
                        remove.assert_not_called()

    def test_calendar_reminders_include_weekends_and_use_yanao_time(self):
        self.task[a.PUBLICATION] = a.PUBLISHED
        self.task["Срок исполнения"] = "2027-01-30"
        for day, expected in [(23, "Через 7 дней"), (24, ""), (26, ""), (27, "Через 3 дня"),
                              (28, "Через 2 дня"), (29, "Завтра")]:
            with self.subTest(day=day):
                now = datetime.fromisoformat(f"2027-01-{day}T04:30:00+00:00")
                notices, _ = n.collect(self.client, self.allowed, now)
                digests = [notice for notice in notices if notice.key.startswith("digest:")]
                self.assertEqual(len(digests), 2 if expected else 0)
                for notice in digests:
                    self.assertIn(expected, notice.text)

    def test_one_digest_contains_personal_and_separate_unsent_report_deadlines(self):
        self.task[a.PUBLICATION] = a.PUBLISHED
        self.task["Срок исполнения"] = "2027-01-30"
        self.rows[a.PARTICIPANTS][0]["Срок участника"] = "2027-01-26"
        report = {"_id": "r1", "Поручение": link("t1"), r.PARTICIPANT_LINK: link("p1"),
                  r.SCOPE: r.SHARED, "Вид": a.INTERIM, "Проверка": a.WAITING,
                  "Срок отчёта": "2027-01-25"}
        self.rows[a.REPORTS] = [report]
        self.now = self.now.replace(day=23, hour=9)
        self.send_all()
        digests = [call.args[1] for call in self.send.call_args_list
                   if call.args[0]["user_id"] == "10" and call.args[1].startswith("Сроки")]
        self.assertEqual(len(digests), 1)
        self.assertIn("Через 2 дня · 25.01.2027", digests[0])
        self.assertIn("Через 3 дня · 26.01.2027", digests[0])
        self.assertNotIn("30.01.2027", digests[0])
        self.send.reset_mock()
        self.send_all()
        self.send.assert_not_called()
        report["Проверка"] = a.PENDING
        notices, _ = n.collect(self.client, self.allowed, self.now)
        text = next(notice.text for notice in notices
                    if notice.employee_id == "e1" and notice.key.startswith("digest:"))
        self.assertNotIn("25.01.2027", text)
        self.assertIn("26.01.2027", text)

    def test_publisher_receives_one_summary_after_all_individual_finals_are_accepted(self):
        self.rows[a.EMPLOYEES].append({"_id": "boss", "ФИО": "Постановщик", a.MAX_ID: "40"})
        self.allowed.add("40")
        self.task.update({a.AUTHOR_LINK: link("boss"), a.REVIEWER_LINK: link("e3"), a.PUBLICATION: a.PUBLISHED,
                          a.REPORT_MODE: a.INDIVIDUAL})
        self.task.pop(a.REPORTER)
        file_url = bot.ditable.ORIGIN + "/workspace/demo/asset/files/act.pdf"
        for index in (1, 2):
            self.rows[a.REPORTS].append({
                "_id": f"r{index}", "Поручение": link("t1"), r.PARTICIPANT_LINK: link(f"p{index}"),
                r.SCOPE: r.PERSONAL, "Вид": a.FINAL, "Проверка": a.PENDING, "Результат": f"Готово {index}",
                "Ссылка РСЭД": "https://example.test/result", "Файлы": [{"name": "Акт.pdf", "url": file_url}],
            })

        def update(table, changes):
            for change in changes:
                row = next(item for item in self.rows[table] if item["_id"] == change["row_id"])
                row.update(change["row"])

        self.client.update_rows.side_effect = update
        self.send_all()
        self.send.reset_mock()
        for index in (1, 2):
            data = r.overview(self.client, "30")
            report = data.report(f"r{index}")
            draft = r.review(data, "30", report.id, report.version, a.ACCEPTED)
            r.save(self.client, "30", draft, "fixture")
            self.send_all()
            summaries = [call for call in self.send.call_args_list if call.args[0]["user_id"] == "40"]
            self.assertEqual(len(summaries), index - 1)
        self.assertIn("Готово 1", summaries[0].args[1])
        self.assertIn("Готово 2", summaries[0].args[1])
        self.assertEqual(summaries[0].args[2][0][0][1], "assignment_notice:summary:t1")

        data = r.overview(self.client, "40")
        card, buttons, _ = bot.assignment_menu.summary_card(data, "t1")
        self.assertIn("Принято итоговых отчётов — 2", card)
        self.assertIn("Принял(а) Проверяющий", card)
        self.assertIn("assignments:report:r2", str(buttons))
        _, report_buttons, _ = bot.assignment_menu.report_card(data, "r1")
        self.assertIn(file_url, str(report_buttons))
        self.assertNotIn("assignments:accept:", str(report_buttons))
        other = r.overview(self.client, "10")
        with self.assertRaises(PermissionError):
            bot.assignment_menu.summary_card(other, "t1")
        with self.assertRaises(PermissionError):
            other.report("r2")

        self.send.reset_mock()
        n.recover()
        self.send_all()
        self.send.assert_not_called()

    def test_shared_summary_requires_the_accepted_common_final_and_excludes_old_archives(self):
        self.task.update({a.AUTHOR_LINK: link("e3"), a.PUBLICATION: a.PUBLISHED, "Состояние": a.CLOSED})
        common = {"_id": "r1", "Поручение": link("t1"), r.PARTICIPANT_LINK: link("p1"),
                  r.SCOPE: r.SHARED, "Вид": a.FINAL, "Проверка": a.ACCEPTED, "Результат": "Свод готов"}
        self.rows[a.REPORTS] = [common, {
            **common, "_id": "r2", r.PARTICIPANT_LINK: link("p2"),
            r.SCOPE: r.MATERIALS, "Проверка": a.REVISION, "Результат": "Черновые материалы",
        }]
        self.send_all()
        self.assertFalse(any("Итоговая сводка" in call.args[1] for call in self.send.call_args_list))
        r.record_summary_ready("fixture", "t1")
        common["Проверка"] = a.PENDING
        self.send_all()
        self.assertFalse(any(call.args[0]["user_id"] == "30" for call in self.send.call_args_list))
        common["Проверка"] = a.ACCEPTED
        self.send_all()
        [summary] = [call for call in self.send.call_args_list if call.args[0]["user_id"] == "30"]
        self.assertIn("Свод готов", summary.args[1])
        self.assertNotIn("Черновые материалы", summary.args[1])
