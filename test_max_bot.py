import datetime as dt
import json
import queue
import tempfile
import unittest
import zipfile
from unittest import mock

import max_bot as b


class MaxBotTest(unittest.TestCase):
    def setUp(self):
        b.processed_callbacks.clear()
        b.ACCESS_ADMIN_USER_IDS = {"42", "23325864"}
        b.sessions.clear()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        menu_db = mock.patch.object(b.employee_registry, "DATABASE", b.Path(temp.name) / "employees.sqlite3")
        menu_db.start()
        self.addCleanup(menu_db.stop)
        access_file = b.Path(temp.name) / "administrative-user-ids"
        access_file.write_text("42\n", encoding="utf-8")
        access_patch = mock.patch.object(b, "ADMINISTRATIVE_USERS_FILE", access_file)
        access_patch.start()
        self.addCleanup(access_patch.stop)

    def test_last_full_week(self):
        self.assertEqual(b.last_full_week(dt.date(2026, 7, 29)), (dt.date(2026, 7, 20), dt.date(2026, 7, 26)))

    def test_last_full_month(self):
        self.assertEqual(b.last_full_month(dt.date(2026, 7, 29)), (dt.date(2026, 6, 1), dt.date(2026, 6, 30)))

    def test_current_week(self):
        self.assertEqual(b.current_week(dt.date(2026, 7, 29)), (dt.date(2026, 7, 27), dt.date(2026, 8, 2)))

    def test_parse_ru_date(self):
        self.assertEqual(b.parse_ru_date("29.07.2026"), dt.date(2026, 7, 29))
        self.assertEqual(b.parse_ru_date("2026-07-29"), dt.date(2026, 7, 29))
        self.assertIsNone(b.parse_ru_date("29/07/2026"))

    def test_message_id_shapes(self):
        self.assertEqual(b.message_id({"message": {"body": {"mid": "m1"}}}), "m1")
        self.assertEqual(b.message_id({"body": {"mid": "m2"}}), "m2")

    def test_default_access_admin_is_configured(self):
        self.assertIn("23325864", {b.normalize_user_id(item) for item in b.ACCESS_ADMIN_USER_IDS})

    def test_unauthorized_start_requests_contact(self):
        b.ACCESS_ADMIN_USER_IDS = {"23325864"}
        calls = []

        def fake_request(method, path, params=None, body=None, **_kwargs):
            calls.append((method, path, params, body))
            return {"message": {"body": {"mid": "m1"}}}

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(b, "ALLOWED_USERS_FILE", b.Path(tmp) / "allowed.json"):
                with mock.patch.object(b, "request", side_effect=fake_request):
                    with mock.patch.object(b.time, "sleep"):
                        b.handle({"user_id": 100}, "/start")

        self.assertEqual(calls[0][1], "/messages")
        self.assertEqual(calls[0][2], {"user_id": 100})
        self.assertEqual(calls[0][3]["attachments"][0]["payload"]["buttons"][0][0]["type"], "request_contact")
        self.assertEqual(calls[0][3]["attachments"][0]["payload"]["buttons"][1][0]["payload"], "employee_id")

    def test_contact_request_notifies_admin(self):
        b.ACCESS_ADMIN_USER_IDS = {"23325864"}
        sent = []
        target = {"user_id": 100, "_contact": {"phone": "+79990000000", "first_name": "Ivan"}}

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(b, "ALLOWED_USERS_FILE", b.Path(tmp) / "allowed.json"):
                with mock.patch.object(b, "send_text", side_effect=lambda target, text, buttons=None: sent.append((target, text, buttons)) or {}):
                    b.handle(target, "")

        self.assertEqual(sent[0][0], {"user_id": "23325864"})
        self.assertIn("Пользователь: 100", sent[0][1])
        self.assertEqual(sent[0][2][0][0][1], "access:allow:100")
        self.assertEqual(sent[0][2][0][1][1], "access:deny:100")
        self.assertEqual(sent[1][0], target)
        self.assertIn("«Получить ID»", sent[1][1])
        self.assertEqual(sent[1][2], [[b.EMPLOYEE_ID_BUTTON]])

    def test_admin_allows_access_and_user_can_start(self):
        b.ACCESS_ADMIN_USER_IDS = {"23325864"}
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(b, "ALLOWED_USERS_FILE", b.Path(tmp) / "allowed.json"):
                shown = []
                requests = []

                def fake_request(method, path, params=None, body=None, **_kwargs):
                    requests.append((method, path, params, body))
                    return {"success": True}

                with mock.patch.object(b, "show_menu", side_effect=lambda target, text, buttons: shown.append((target, text, buttons))):
                    with mock.patch.object(b, "request", side_effect=fake_request):
                        with mock.patch.object(b, "answer_callback"):
                            b.handle({"user_id": 23325864}, "", "access:allow:100", "cb1", "admin-message-1")

                self.assertIn("100", b.load_allowed_users())
                self.assertEqual(shown[0][0], {"user_id": "100"})
                self.assertIn("Доступ разрешен", shown[0][1])
                self.assertIn("«Получить ID»", shown[0][1])
                self.assertEqual(shown[0][2], b.main_buttons({"user_id": 100}))
                self.assertEqual(requests, [("DELETE", "/messages", {"message_id": "admin-message-1"}, None)])

                shown.clear()
                with mock.patch.object(b, "show_menu", side_effect=lambda _target, text, _buttons: shown.append(text)):
                    b.handle({"user_id": 100}, "/start")

        self.assertEqual(shown[0], "Главное меню")

    def test_admin_denies_access_and_deletes_request(self):
        b.ACCESS_ADMIN_USER_IDS = {"23325864"}
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(b, "ALLOWED_USERS_FILE", b.Path(tmp) / "allowed.json"):
                sent = []
                requests = []

                def fake_request(method, path, params=None, body=None, **_kwargs):
                    requests.append((method, path, params, body))
                    return {"success": True}

                with mock.patch.object(b, "send_text", side_effect=lambda target, text, buttons=None: sent.append((target, text, buttons)) or {}):
                    with mock.patch.object(b, "request", side_effect=fake_request):
                        with mock.patch.object(b, "answer_callback"):
                            b.handle({"user_id": 23325864}, "", "access:deny:100", "cb1", "admin-message-1")

                self.assertNotIn("100", b.load_allowed_users())
                self.assertEqual(sent[0][0], {"user_id": "100"})
                self.assertIn("отклонен", sent[0][1])
                self.assertEqual(requests, [("DELETE", "/messages", {"message_id": "admin-message-1"}, None)])

    def test_access_request_buttons_removed_if_delete_is_rejected(self):
        target = {"user_id": 42}
        with (
            mock.patch.object(b, "request", side_effect=[{"success": False}, {"success": True}]) as request,
            mock.patch.object(b, "send_text") as send_text,
            mock.patch.object(b, "answer_callback", side_effect=RuntimeError("notification failed")),
        ):
            b.handle(target, "", "access:deny:100", "cb1", "admin-message-1")

        self.assertEqual(request.call_args_list, [
            mock.call("DELETE", "/messages", {"message_id": "admin-message-1"}),
            mock.call("PUT", "/messages", {"message_id": "admin-message-1"}, {
                "text": "Пользователь 100 отклонен.",
                "attachments": [],
            }),
        ])
        send_text.assert_called_once_with({"user_id": "100"}, "Доступ отклонен администратором.")

    def test_non_admin_cannot_approve_access(self):
        b.ACCESS_ADMIN_USER_IDS = {"23325864"}
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(b, "ALLOWED_USERS_FILE", b.Path(tmp) / "allowed.json"):
                with mock.patch.object(b, "answer_callback") as answer:
                    b.handle({"user_id": 999}, "", "access:allow:100", "cb1")

                self.assertNotIn("100", b.load_allowed_users())
                answer.assert_called_once_with("cb1", "Недостаточно прав")

    def test_request_uses_configured_http_timeout(self):
        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                pass

            def read(self):
                return b"{}"

        old_token = b.TOKEN
        old_timeout = b.HTTP_TIMEOUT_SECONDS
        b.TOKEN = "token"
        b.HTTP_TIMEOUT_SECONDS = 7
        try:
            with mock.patch.object(b.urllib.request, "urlopen", return_value=Response()) as urlopen:
                b.request("GET", "/me")
        finally:
            b.TOKEN = old_token
            b.HTTP_TIMEOUT_SECONDS = old_timeout

        self.assertEqual(urlopen.call_args.kwargs["timeout"], 7)

    def test_poll_uses_long_poll_timeout_plus_margin(self):
        def fake_request(_method, _path, params, **kwargs):
            self.assertEqual(params["timeout"], 30)
            self.assertEqual(kwargs["timeout"], 35)
            raise KeyboardInterrupt

        with mock.patch.object(b, "request", side_effect=fake_request):
            with self.assertRaises(KeyboardInterrupt):
                b.poll()

    def test_show_menu_falls_back_when_edit_is_rejected(self):
        b.sessions.clear()
        b.sessions["42"] = b.Session(menu_message_id="old")
        calls = []

        def fake_request(method, path, params=None, body=None):
            calls.append((method, path, params))
            if method == "PUT":
                return {"success": False, "message": "error.edit.wrong.author"}
            return {"message": {"body": {"mid": "new"}}}

        with mock.patch.object(b, "request", side_effect=fake_request):
            with mock.patch.object(b.time, "sleep"):
                b.show_menu({"user_id": 42}, "Меню", b.main_buttons({"user_id": 42}))

        self.assertEqual(calls[0], ("PUT", "/messages", {"message_id": "old"}))
        self.assertEqual(calls[1][0:2], ("POST", "/messages"))
        self.assertEqual(b.sessions["42"].menu_message_id, "new")

    def test_assignment_notice_reuses_saved_menu_after_restart(self):
        target = {"user_id": 42, "chat_id": 712, "_private_chat": True}
        rows = [[("Главное меню", "main")]]
        with (mock.patch.object(b, "is_allowed", return_value=True),
              mock.patch.object(b, "handle_employee_registry", return_value=False),
              mock.patch.object(b, "safe_ack_callback"),
              mock.patch.object(b, "assignment_response", return_value=("Мои поручения", rows, "")),
              mock.patch.object(b, "assignment_queue") as work,
              mock.patch.object(b.assignments, "configured_token", return_value="fixture"),
              mock.patch.object(b, "request", side_effect=[
                  {"message": {"body": {"mid": "menu"}}}, {"success": True}, {"success": True},
              ]) as request,
              mock.patch.object(b.time, "sleep")):
            b.show_menu({"user_id": 42}, "Главное меню", rows)
            b.sessions.clear()
            b.handle(target, "", "assignment_notice:list", "notice", "notice-mid")
            b.run_assignment_request(*work.put_nowait.call_args.args[0])
        calls = [(call.args[0], call.args[2].get("message_id")) for call in request.call_args_list]
        self.assertEqual(calls, [("POST", None), ("PUT", "menu"), ("DELETE", "notice-mid")])
        self.assertEqual(b.get_session(target).menu_message_id, "menu")

    def test_first_notice_can_become_the_menu_and_survive_the_next_notice(self):
        target = {"user_id": 42}
        choice = b.AssignmentRequest("assignments", "", notice_message_id="first")
        session = b.get_session(target)
        session.assignment_request = choice
        with (mock.patch.object(b, "is_allowed", return_value=True),
              mock.patch.object(b, "assignment_response", return_value=("Мои поручения", [], "")),
              mock.patch.object(b, "request", return_value={"success": True}) as request,
              mock.patch.object(b.time, "sleep"),
              mock.patch.object(b.assignment_notices, "remember_message", return_value="first")):
            b.run_assignment_request(target, session, choice)
            b.sessions.clear()
            b.clean_previous_assignment_notice("base", "42", mock.Mock(), {"mid": "next"})
        self.assertEqual([(call.args[0], call.args[2].get("message_id")) for call in request.call_args_list],
                         [("PUT", "first")])
        self.assertEqual(b.get_session(target).menu_message_id, "first")

    def test_full_menu_flow_reuses_menu_message(self):
        b.sessions.clear()
        target = {"user_id": 42}
        calls = []
        menus = []

        def fake_request(method, path, params=None, body=None):
            calls.append((method, path, params))
            menus.append([button["payload"] for row in body["attachments"][0]["payload"]["buttons"] for button in row])
            if method == "POST":
                return {"message": {"body": {"mid": "menu-1"}}}
            return {"success": True}

        def fake_start_job(_target, start, end, court):
            return b.Job("j1", _target, start, end, court, b.Path("out"))

        with mock.patch.object(b, "request", side_effect=fake_request):
            with mock.patch.object(b, "ack_callback"):
                with mock.patch.object(b.time, "sleep"):
                    with mock.patch.object(b, "start_job", side_effect=fake_start_job):
                        for i, payload in enumerate(("start", "administrative", "period", "period_current", "court:all", "run_confirm")):
                            b.handle(target, "", payload, f"cb{i}")

        self.assertEqual(menus[0], [
            "administrative", "consultant", "employee_id", "vacation", "pdf_tools", "excel_tools", "polls", "inspector", "assignment_control",
        ])
        self.assertEqual(menus[1], ["case_lookup", "case_watches", "period_current", "month", "period", "status", "cancel", "main"])
        self.assertEqual([call[0] for call in calls], ["POST", "PUT", "PUT", "PUT", "PUT", "PUT"])
        self.assertEqual({call[2]["message_id"] for call in calls[1:]}, {"menu-1"})
        self.assertEqual(b.sessions["42"].step, "running")

    def test_assignment_control_menu_works_before_ditable_is_connected(self):
        target = {"user_id": 42}
        group = {"user_id": 42, "chat_id": 500}
        with (
            mock.patch.object(b.assignments, "configured_token", return_value=""),
            mock.patch.object(b, "safe_ack_callback"),
            mock.patch.object(b, "show_menu") as show,
            mock.patch.object(b, "send_text") as send,
            mock.patch.object(b, "assignment_queue") as work,
        ):
            self.assertIn([("📋 Контроль исполнения", "assignment_control")], b.main_buttons(target))
            self.assertNotIn([("📋 Контроль исполнения", "assignment_control")], b.main_buttons(group))
            b.handle(target, "", "assignment_control", "control")
            self.assertEqual(show.call_args.args[1], "Контроль исполнения")
            self.assertTrue(all(len(row) == 1 for row in show.call_args.args[2]))
            actions = [value for row in show.call_args.args[2] for _, value in row]
            self.assertEqual(actions, [
                "assignments", "assignments:soon", "assignments:late", "assignments:pending",
                "assignments:revision", "assignments:archive", "assignments:dashboard", "main",
            ])
            for index, action in enumerate(actions[:-1]):
                b.handle(target, "", action, f"pending-{index}")
                self.assertIn("База поручений пока не подключена", show.call_args.args[1])
            b.handle(group, "", "assignment_control", "group")
            self.assertIn("личном чате", send.call_args.args[1])
            work.put_nowait.assert_not_called()

    def test_okr_storage_link_requires_the_viewer_role_and_a_private_chat(self):
        settings = {
            "SGSN_OKR_WEB_URL": "https://okr-public.storage.yandexcloud.net/okr.html",
            "SGSN_OKR_MAX_BOT_USERNAME": "test_bot",
            "SGSN_OKR_ALLOWED_USER_IDS": "42",
            "SGSN_OKR_S3_BUCKET": "okr-private",
            "SGSN_OKR_S3_ACCESS_KEY": "example-access-key",
            "SGSN_OKR_S3_SECRET_KEY": "example-secret-key",
        }
        with (
            mock.patch.dict(b.os.environ, settings),
            mock.patch.object(b.okr_data, "read_snapshot", return_value={"year": 2026}),
            mock.patch.object(b, "is_allowed", return_value=True),
            mock.patch.object(b, "safe_ack_callback"),
            mock.patch.object(b, "show_menu") as show,
        ):
            self.assertIn([("📈 ОКР службы", "okr_open")], b.main_buttons({"user_id": 42}))
            for target, callback_id in [({"user_id": 99}, "other"), ({"user_id": 42, "chat_id": 100}, "group")]:
                b.handle(target, "", "okr_open", callback_id)
            for call in show.call_args_list:
                self.assertNotIn("open_app", str(b.keyboard(call.args[2])))
            b.handle({"user_id": 42}, "", "okr_open", "allowed")
            buttons = b.keyboard(show.call_args.args[2])["payload"]["buttons"]
            launch = buttons[0][0]
            self.assertEqual(launch["type"], "open_app")
            self.assertEqual(launch["text"], "📈 Открыть сводку")
            self.assertEqual(launch["web_app"], "test_bot")
            self.assertRegex(launch["payload"], r"^[A-Za-z0-9_-]{1,512}$")
            self.assertEqual(buttons[1][0]["payload"], "okr_open")

    def test_okr_dashboard_access_requires_bot_admission_and_okr_access(self):
        with (
            mock.patch.dict(b.os.environ, {"SGSN_OKR_ALLOWED_USER_IDS": "42,99"}),
            mock.patch.object(b, "load_allowed_users", return_value={"100"}),
        ):
            self.assertEqual(b.okr_dashboard_viewer_ids(), {"42"})

    def test_inspector_cabinet_requires_identity_and_delivers_only_to_its_private_chat(self):
        target = {"user_id": 42}
        tasks = queue.Queue()
        assigned = [b.inspector_registry.InspectorObject("Мой объект", "ООО Пример", "Строительство", ())]
        reports = []

        def capture_report(recipient, paths, caption, *, can_deliver):
            self.assertTrue(can_deliver())
            contents = {}
            for path in paths:
                if path.suffix == ".pdf":
                    self.assertTrue(path.read_bytes().startswith(b"%PDF-"))
                    contents[".pdf"] = ""
                else:
                    with zipfile.ZipFile(path) as workbook:
                        contents[path.suffix] = workbook.read("xl/worksheets/sheet1.xml").decode()
            reports.append((recipient, caption, contents))

        with (
            mock.patch.object(b, "show_menu") as menu,
            mock.patch.object(b, "send_text") as reply,
            mock.patch.object(b, "ack_callback"),
            mock.patch.object(b, "inspector_queue", tasks),
            mock.patch.object(b.inspector_registry, "confirmed_name") as confirmed,
            mock.patch.object(b.inspector_registry, "connect"),
            mock.patch.object(b.inspector_registry, "load_objects", return_value=assigned) as load_objects,
            mock.patch.object(b, "write_inspector_pdf", side_effect=lambda path, *_args, **_kwargs: path.write_bytes(b"%PDF-")),
            mock.patch.object(b, "upload_and_send_files", side_effect=capture_report),
        ):
            b.handle(target, "", "inspector", "cabinet")
            self.assertIn([("🏢 Мои объекты", "inspector_objects")], menu.call_args.args[2])
            self.assertIn([("📋 Мои проверки", "inspector_checks")], menu.call_args.args[2])
            b.handle({"user_id": 42, "chat_id": 200}, "", "inspector_objects", "group")
            self.assertIn("личном чате", reply.call_args.args[1])
            confirmed.return_value = None
            b.handle(target, "", "inspector_objects", "no-id")
            self.assertIn([b.EMPLOYEE_ID_BUTTON], menu.call_args.args[2])
            self.assertTrue(tasks.empty())
            confirmed.return_value = "Иванов Иван Иванович"
            b.handle(target, "", "inspector_objects", "my-objects")
            task = tasks.get_nowait()
            with mock.patch.object(tasks, "get", side_effect=[task, KeyboardInterrupt]):
                with self.assertRaises(KeyboardInterrupt):
                    b.inspector_worker()

            self.assertIn("Мой объект", menu.call_args.args[1])
            b.handle(target, "", "inspector_page:0", "objects-page")
            self.assertTrue(tasks.empty())
            self.assertEqual(len(reports), 1)
            b.handle(target, "", "inspector_checks", "my-checks")
            self.assertEqual(
                [button[0] for row in menu.call_args.args[2][:2] for button in row],
                ["Месяц", "Квартал", "Полугодие", "Год"],
            )
            b.handle(target, "", "inspector_period:quarter:2027", "quarters")
            self.assertIn(("II квартал", "inspector_report:quarter:2027:1"), menu.call_args.args[2][0])
            self.assertTrue(tasks.empty())
            b.handle(target, "", "inspector_report:quarter:2027:1", "check-report")
            task = tasks.get_nowait()
            with mock.patch.object(tasks, "get", side_effect=[task, KeyboardInterrupt]):
                with self.assertRaises(KeyboardInterrupt):
                    b.inspector_worker()

        self.assertEqual(load_objects.call_args.args[1], "Иванов Иван Иванович")
        self.assertEqual(menu.call_args.args[0], target)
        self.assertEqual([report[0] for report in reports], [target, target, target])
        self.assertEqual([list(report[2]) for report in reports], [[".xlsx", ".pdf"], [".pdf"], [".xlsx"]])
        self.assertIn("Мой объект", reports[0][2][".xlsx"])
        self.assertIn("Статус строительства", reports[0][2][".xlsx"])
        self.assertIn("PDF · Мои проверки · II квартал 2027", reports[1][1])
        self.assertIn("Строк без определённого периода — 1", reports[1][1])
        self.assertNotIn("Мой объект", reports[2][2][".xlsx"])

    def test_inspector_files_share_one_max_message(self):
        target = {"user_id": 42}
        paths = [b.Path("objects.xlsx"), b.Path("objects.pdf")]
        with (
            mock.patch.object(b, "request", side_effect=[{"url": "https://upload.test/1"}, {"url": "https://upload.test/2"}, {}]) as req,
            mock.patch.object(b, "multipart_upload", side_effect=[{"token": "xlsx"}, {"token": "pdf"}]),
            mock.patch.object(b.time, "sleep"),
        ):
            b.upload_and_send_files(target, paths, "Мои объекты")
        self.assertEqual(req.call_args_list, [
            mock.call("POST", "/uploads", {"type": "file"}),
            mock.call("POST", "/uploads", {"type": "file"}),
            mock.call("POST", "/messages", target, {
                "text": "Мои объекты", "attachments": [
                    {"type": "file", "payload": {"token": "xlsx"}},
                    {"type": "file", "payload": {"token": "pdf"}},
                ],
            }),
        ])

    def test_week_export_is_shared_and_remains_available_after_restart(self):
        b.ADMINISTRATIVE_USERS_FILE.write_text("42\n81\n", encoding="utf-8")
        first = {"user_id": 42}
        second = {"user_id": 81}
        start, end = dt.date(2026, 12, 14), dt.date(2026, 12, 20)
        court = "noyabrsky--ynao.sudrf.ru"
        exports = queue.Queue()
        deliveries = queue.Queue()

        def finish_export(*_args, **_kwargs):
            output = job.outdir
            output.mkdir(parents=True)
            (output / "report.xlsx").write_bytes(b"xlsx from the first request")
            (output / "report.csv").write_text("Номер дела\n5-123/2026\n", encoding="utf-8")
            (output / "run_log.csv").write_text("Суд,Дата,URL,Ошибка,Детали\n", encoding="utf-8")
            return mock.Mock(returncode=0, stdout="rows=1", stderr="")

        def upload(target, path, _caption):
            uploaded.append((target, path.name, path.read_bytes()))

        uploaded = []
        with (
            tempfile.TemporaryDirectory() as temp,
            mock.patch.object(b, "show_menu") as menu,
            mock.patch.object(b, "ack_callback"),
            mock.patch.object(b, "current_week", return_value=(start, end)),
            mock.patch.object(b, "job_queue", exports),
            mock.patch.object(b, "report_delivery_queue", deliveries),
            mock.patch.dict(b.jobs, clear=True),
            mock.patch.object(b, "upload_and_send_file", side_effect=upload),
            mock.patch.object(b.subprocess, "run", side_effect=finish_export) as generate,
        ):
            with mock.patch.object(b, "OUTPUT_ROOT", b.Path(temp)):
                for target in (first, second):
                    b.handle(target, "", "period_current", f"period-{target['user_id']}")
                    b.handle(target, "", f"court:{court}", f"court-{target['user_id']}")
                    b.handle(target, "", "run_confirm", f"confirm-{target['user_id']}")
                self.assertEqual(exports.qsize(), 1)
                self.assertIn("уже собирается", menu.call_args.args[1])
                job = exports.get_nowait()
                self.assertEqual(b.sessions["81"].last_job, job.id)
                with mock.patch.object(exports, "get", side_effect=[job, KeyboardInterrupt]):
                    with self.assertRaises(KeyboardInterrupt):
                        b.worker()

                b.jobs.clear()
                b.sessions.clear()
                b.handle(second, "", "period_current", "period-again")
                b.handle(second, "", f"court:{court}", "court-again")
                self.assertIn("Выгрузка уже готова", menu.call_args.args[1])
                self.assertEqual(menu.call_args.args[2][0], [("📥 Получить готовую", "week_download")])
                b.handle(second, "", "week_download", "download")
                saved_job = deliveries.get_nowait()
                with mock.patch.object(deliveries, "get", side_effect=[saved_job, KeyboardInterrupt]):
                    with self.assertRaises(KeyboardInterrupt):
                        b.report_delivery_worker()

                self.assertIn((second, "report.xlsx", b"xlsx from the first request"), uploaded)
                generate.assert_called_once()
                self.assertTrue(exports.empty())
                b.handle(second, "", "week_refresh", "refresh")
                refresh = exports.get_nowait()
                self.assertIsNone(refresh.saved_report)
                self.assertNotEqual(refresh.outdir, job.outdir)

    def test_weekly_catalog_recognizes_an_existing_report_by_exact_scope(self):
        start, end = dt.date(2026, 12, 14), dt.date(2026, 12, 20)
        court = "noyabrsky--ynao.sudrf.ru"
        other = "nadymsky--ynao.sudrf.ru"
        with tempfile.TemporaryDirectory() as temp:
            root = b.Path(temp)
            report = root / "bot" / "existing-job"
            schedules = report / "cache" / "schedules" / court
            schedules.mkdir(parents=True)
            for day in range(6):
                (schedules / f"{start + dt.timedelta(days=day)}.html").touch()
            (report / "report.xlsx").write_bytes(b"xlsx")
            (report / "report.csv").write_text("Номер дела\n5-123/2026\n", encoding="utf-8")
            (report / "run_log.csv").write_text(
                f"Суд,Дата,URL,Ошибка,Детали\nСуд,2026-12-20,https://{court}/modules.php?H_date=20.12.2026,Timeout,\n",
                encoding="utf-8",
            )
            saved = b.weekly_reports.find(root, start, end, court, {court, other})
            self.assertEqual(saved.outdir, report)
            self.assertTrue(saved.partial)
            self.assertIsNone(b.weekly_reports.find(root, start, end, None, {court, other}))
            self.assertIsNone(b.weekly_reports.find(root, start, end, other, {court, other}))
            self.assertIsNone(b.weekly_reports.find(root, start - dt.timedelta(days=7), end - dt.timedelta(days=7), court, {court, other}))

    def test_administrative_access_is_independent_and_denies_groups_and_old_buttons(self):
        b.ADMINISTRATIVE_USERS_FILE.write_text("42\n81\n", encoding="utf-8")
        production_only = {"user_id": 81}
        general_only = {"user_id": 82}
        admin_group = {"user_id": 42, "chat_id": 200}
        with (
            tempfile.TemporaryDirectory() as temp,
            mock.patch.object(b, "show_menu") as menu,
            mock.patch.object(b, "ack_callback"),
            mock.patch.object(b, "start_job") as start_job,
            mock.patch.object(b, "save_weekly_chat") as save_weekly_chat,
            mock.patch.object(b, "request", return_value={"message": {"body": {"mid": "access-menu"}}}) as request,
            mock.patch.object(b.time, "sleep"),
        ):
            root = b.Path(temp)
            with (
                mock.patch.object(b, "ALLOWED_USERS_FILE", root / "allowed.json"),
                mock.patch.object(b.employee_registry, "DATABASE", root / "employees.sqlite3"),
            ):
                b.save_allowed_users({"82"})
                self.assertFalse(b.is_allowed(production_only))
                b.handle(production_only, "/start")
                keyboard = request.call_args.args[3]["attachments"][0]["payload"]["buttons"]
                self.assertEqual(keyboard[-1][0]["payload"], "administrative")
                b.handle(production_only, "", "administrative", "entry", "access-menu")
                self.assertEqual(menu.call_args.args[2], b.administrative_buttons())
                b.handle(production_only, "", "period_custom", "custom", "access-menu")
                b.handle(production_only, "01.12.2026")
                self.assertEqual(b.sessions["81"].step, "to")

                b.handle(general_only, "/start")
                self.assertNotIn([b.ADMINISTRATIVE_BUTTON], menu.call_args.args[2])
                for action in ("administrative", "/month", "/week", "/period", "/status", "/weekly_here", "court:all", "run_confirm"):
                    with self.subTest(action=action):
                        b.handle(general_only, "", action, f"denied-{action}", "old-menu")
                        self.assertIn("сотрудникам с разрешением", menu.call_args.args[1])
                        self.assertNotIn([b.ADMINISTRATIVE_BUTTON], menu.call_args.args[2])
                b.sessions["82"].step = "from"
                b.handle(general_only, "01.12.2026")
                self.assertIsNone(b.sessions["82"].date_from)

                b.handle(admin_group, "/month")
                self.assertIn("в личном чате", menu.call_args.args[1])
                self.assertNotIn([b.ADMINISTRATIVE_BUTTON], menu.call_args.args[2])
                start_job.assert_not_called()
                save_weekly_chat.assert_not_called()

    def test_case_lookup_uses_the_administrative_allowlist_and_reports_a_public_card(self):
        target = {"user_id": 42}
        jobs = queue.Queue()
        host = "noyabrsky--ynao.sudrf.ru"
        link = f"https://{host}/modules.php?name=sud_delo&name_op=case&case_id=17"
        found = b.case_search.LookupResult([b.case_search.Match(host, link)], 0, 1, True)
        with (
            mock.patch.object(b, "show_menu") as menu,
            mock.patch.object(b, "send_text") as reply,
            mock.patch.object(b, "ack_callback"),
            mock.patch.object(b, "case_lookup_queue", jobs),
            mock.patch.object(b.case_search, "find", return_value=found) as find,
        ):
            b.handle({"user_id": 23325864}, "", "case_lookup", "denied")
            self.assertIn("сотрудникам с разрешением", menu.call_args.args[1])
            b.handle({"user_id": 42, "chat_id": 200}, "", "case_lookup", "group")
            self.assertIn("в личном чате", menu.call_args.args[1])
            self.assertTrue(jobs.empty())
            b.handle(target, "", "case_lookup", "lookup")
            self.assertIn("Введите номер дела", menu.call_args.args[1])
            b.handle(target, "123")
            self.assertIn("номер дела целиком", menu.call_args.args[1])
            b.handle(target, "№ 5–00123 / 2026")
            b.handle(target, "5-124/2026")
            reply.assert_called_once_with(target, "Поиск ещё идёт.")
            job = jobs.get_nowait()
            with mock.patch.object(jobs, "get", side_effect=[job, KeyboardInterrupt]):
                with self.assertRaises(KeyboardInterrupt):
                    b.case_lookup_worker()

            self.assertEqual(find.call_args.args[0], "5-123/2026")
            self.assertIn("Ноябрьский городской суд", menu.call_args.args[1])
            card = b.keyboard(menu.call_args.args[2])["payload"]["buttons"][0][0]
            self.assertEqual(card, {"type": "link", "text": "📄 Открыть карточку", "url": link})
            self.assertIsNone(b.sessions["42"].case_lookup)

    def test_case_watch_button_requires_an_authorized_card_and_supports_unsubscribe(self):
        target = {"user_id": 42}
        host = "noyabrsky--ynao.sudrf.ru"
        case_url = f"https://{host}/modules.php?name=sud_delo&name_op=case&case_id=17"
        sess = b.Session(step="case_lookup", case_choices={"sample": ("5-123/2026", b.case_search.Match(host, case_url))})
        b.sessions["42"] = sess
        with (
            tempfile.TemporaryDirectory() as temp,
            mock.patch.object(b, "show_menu") as menu,
            mock.patch.object(b, "ack_callback"),
        ):
            with mock.patch.object(b.case_tracking, "DATABASE", b.Path(temp) / "cases.sqlite3"):
                b.handle({"user_id": 23325864}, "", "case_watch:sample", "denied")
                self.assertIn("сотрудникам с разрешением", menu.call_args.args[1])
                b.handle(target, "", "case_watch:sample", "follow")
                self.assertIn("Подписка включена.", menu.call_args.args[1])
                case = b.case_tracking.subscriptions("42", 0)[0]
                self.assertEqual(case["url"], case_url)
                b.sessions.clear()
                b.handle(target, "", "case_watches", "list")
                self.assertIn("5-123/2026", menu.call_args.args[1])
                b.handle(target, "", f"case_unwatch:{case['id']}", "unsubscribe")
                self.assertEqual(b.case_tracking.subscriptions("42", 0), [])

    def test_poll_publish_sends_to_the_audience_and_accepts_one_vote_from_notification(self):
        creator = {"user_id": 81}
        member = {"user_id": 82, "chat_id": 122, "_private_chat": True}
        with (
            tempfile.TemporaryDirectory() as temp,
            mock.patch.object(b, "show_menu") as menu,
            mock.patch.object(b, "send_text", side_effect=[{}, b.urllib.error.HTTPError("", 403, "", None, None)]) as send,
            mock.patch.object(b, "ack_callback"),
            mock.patch.object(b, "answer_callback") as answer,
            mock.patch.object(b, "request") as request,
            mock.patch.object(b.time, "sleep", side_effect=KeyboardInterrupt),
            mock.patch.object(b, "poll_recipients", return_value=({"82": "Сотрудник Один", "83": "Сотрудник Два"}, "combined")),
        ):
            tmp = b.Path(temp)
            with (
                mock.patch.object(b.polls, "DATABASE", tmp / "polls.sqlite3"),
                mock.patch.object(b, "POLL_ADMINS_FILE", tmp / "poll-admin-user-ids"),
                mock.patch.object(b.employee_registry, "DATABASE", tmp / "employees.sqlite3"),
            ):
                b.POLL_ADMINS_FILE.write_text("81\n", encoding="utf-8")
                b.handle({"user_id": 42}, "", "poll_new", "non-poll-admin")
                self.assertIn("администраторам опросов", menu.call_args.args[1])
                b.handle(creator, "", "poll_new", "new")
                b.handle(creator, "Когда провести планёрку?")
                b.handle(creator, "09:00\n10:00")
                self.assertIn("Предпросмотр", menu.call_args.args[1])
                self.assertIsNone(b.polls.pending_audience())
                send.assert_not_called()

                publication = menu.call_args.args[2][0][0][1]
                b.handle(creator, "", publication, "publish")
                poll_id = b.polls.pending_audience()
                self.assertIsNotNone(poll_id)
                with self.assertRaises(KeyboardInterrupt):
                    b.poll_worker()

                self.assertEqual(send.call_count, 2)
                self.assertEqual(send.call_args_list[0].args[0], {"user_id": 82})
                first, second = [row[0][1] for row in send.call_args_list[0].args[2]]
                b.sessions["82"] = b.Session(menu_message_id="current-menu")
                request.side_effect = [
                    {"success": True}, b.urllib.error.HTTPError("", 403, "", None, None), {"success": True},
                ]
                b.handle(*b.extract_event({
                    "update_type": "message_callback",
                    "callback": {"user": {"user_id": 82}, "payload": first, "callback_id": "vote-1"},
                    "message": {"recipient": {"chat_id": 122, "chat_type": "dialog"}, "body": {"mid": "poll-notification"}},
                }))
                answer.assert_called_with("vote-1", "Голос учтён. Спасибо!")
                request.assert_called_once_with("DELETE", "/messages", {"message_id": "poll-notification"})
                b.handle(member, "", second, "vote-2", "older-notification")
                answer.assert_called_with("vote-2", "Ваш голос уже учтён.")
                self.assertEqual(request.call_args_list[1:], [
                    mock.call("DELETE", "/messages", {"message_id": "older-notification"}),
                    mock.call("PUT", "/messages", {"message_id": "older-notification"}, {
                        "text": "Ваш голос уже учтён.", "attachments": [],
                    }),
                ])
                b.handle(member, "", second, "vote-in-menu", "current-menu")
                menu.assert_called_with(member, "Ваш голос уже учтён.", b.POLL_MENU_BUTTONS)
                b.handle({"user_id": 99}, "", first, "foreign-vote", "forwarded-notification")
                answer.assert_called_with("foreign-vote", "Этот опрос вам недоступен.")
                self.assertEqual(request.call_count, 3)

                b.sessions.clear()
                b.handle(creator, "", f"poll_view:{poll_id}", "results")
                result = menu.call_args.args[1]
                self.assertIn("09:00 — 1", result)
                self.assertIn("10:00 — 0", result)
                self.assertIn("Отправлено в MAX — 1 из 2", result)
                self.assertNotIn("Сотрудник Один", result)
                b.handle(creator, "", f"poll_failures:{poll_id}:0", "failures")
                self.assertIn("Сотрудник Два", menu.call_args.args[1])
                b.handle({"user_id": 42}, "", f"poll_close:{poll_id}", "foreign-close")
                self.assertFalse(b.polls.details(poll_id, "81", True)[0]["closed"])
                b.handle(creator, "", f"poll_close:{poll_id}", "close")
                b.handle({"user_id": 83}, "", second, "late-vote", "poll-notification")
                answer.assert_called_with("late-vote", "Опрос закрыт.")

    def test_poll_recipients_include_a_verified_ditable_only_employee(self):
        ditable_only = "Петров Пётр Петрович"
        local = "Иванов Иван Иванович"
        with (
            mock.patch.object(b, "poll_admin_ids", return_value={"81"}),
            mock.patch.object(b.employee_registry, "comparison_rows", return_value=[[], [local, "82", "Совпало по ФИО"]]),
            mock.patch.object(b.employee_registry, "roster_names", return_value=[local, ditable_only]),
            mock.patch.object(b.ditable, "enabled", return_value=True),
            mock.patch.object(b.ditable, "Ditable") as client,
        ):
            client.return_value.find_table.return_value = {
                "columns": [{"name": "ФИО", "key": "name"}, {"name": "MAX ID", "key": "id"}],
            }
            client.return_value.list_rows.return_value = [
                {"name": "Петров Петр Петрович", "id": "83"},
                {"ФИО": local, "MAX ID": "84"},
                {"ФИО": "Сидоров Иван Петрович", "MAX ID": "85"},
            ]
            recipients, source = b.poll_recipients()
        self.assertEqual(source, "combined")
        self.assertEqual(recipients, {"81": "MAX ID 81", "82": local, "83": ditable_only})

    def test_pdf_button_accepts_max_upload_and_queues_pages_in_requested_order(self):
        attachment = {
            "type": "file",
            "payload": {"url": "https://fu.oneme.ru/document.pdf", "token": "file-token"},
            "filename": "Документ.PDF",
            "size": 1024,
        }
        message = {
            "sender": {"user_id": 42},
            "recipient": {"chat_id": 84, "chat_type": "dialog"},
            "body": {"attachments": [attachment]},
        }
        target = {"chat_id": 84, "user_id": 42, "_private_chat": True}
        pending = queue.Queue()
        with (
            mock.patch.object(b, "show_menu") as menu,
            mock.patch.object(b, "send_text") as reply,
            mock.patch.object(b, "ack_callback"),
            mock.patch.object(b, "pdf_queue", pending),
        ):
            b.handle(target, "", "pdf_extract", "pdf-1")
            self.assertIn("Пришлите один PDF-файл", menu.call_args.args[1])
            b.handle(*b.extract_event({"update_type": "message_created", "message": message}))
            self.assertIn("3–5, 12", reply.call_args.args[1])
            b.handle(target, "0")
            self.assertIn("начинается с 1", reply.call_args.args[1])
            self.assertTrue(pending.empty())
            b.handle(target, "7, 3–5, 4")
        recipient, session, document, pages = pending.get_nowait()
        self.assertEqual(b.target_params(recipient), {"chat_id": 84})
        self.assertIs(session.pdf_document, document)
        self.assertEqual(document.url, attachment["payload"]["url"])
        self.assertEqual(pages, [7, 3, 4, 5])

    def test_pdf_merge_keeps_files_in_message_and_attachment_order(self):
        target = {"user_id": 42, "chat_id": 84, "_private_chat": True}
        urls = [f"https://fu.oneme.ru/{index}.pdf" for index in range(1, 4)]
        files = [{"type": "file", "filename": f"{i}.pdf", "payload": {"url": url}, "size": 40} for i, url in enumerate(urls)]
        pending = queue.Queue()

        def merge(sources, result):
            result.write_bytes(b"".join(source.read_bytes() for source in sources))

        merged = []
        with (
            mock.patch.object(b, "show_menu") as menu,
            mock.patch.object(b, "ack_callback"),
            mock.patch.object(b, "pdf_queue", pending),
            mock.patch.object(b.pdf_pages, "download", side_effect=lambda url, path, *_args, **_kw: path.write_bytes(url.encode())),
            mock.patch.object(b.pdf_pages, "merge_files", side_effect=merge),
            mock.patch.object(b, "upload_and_send_file", side_effect=lambda recipient, path, _caption: merged.append((recipient, path.read_bytes()))),
        ):
            b.handle(target, "", "pdf_tools", "pdf-tools")
            b.handle(target, "", "pdf_merge", "pdf-merge")
            b.handle({**target, "_files": files[:2]}, "")
            b.handle({**target, "_files": files[2:]}, "")
            self.assertIn("Добавлено файлов — 3", menu.call_args.args[1])
            b.handle(target, "", "pdf_merge_run", "merge-run")
            job = pending.get_nowait()
            with mock.patch.object(pending, "get", side_effect=[job, KeyboardInterrupt]):
                with self.assertRaises(KeyboardInterrupt):
                    b.pdf_worker()

        self.assertEqual(merged, [(target, "".join(urls).encode())])
        self.assertIsNone(b.get_session(target).pdf_merge)

    def test_pdf_compare_requires_two_versions_and_sends_a_page_report(self):
        target = {"user_id": 42, "chat_id": 84, "_private_chat": True}
        files = [
            {"filename": f"{i}.pdf", "payload": {"url": f"https://fu.oneme.ru/{i}.pdf"}, "size": 512}
            for i in range(1, 4)
        ]
        pending = queue.Queue()
        sent = []

        def capture_report(recipient, path, caption):
            sent.append((recipient, path.read_text(encoding="utf-8-sig"), caption))

        with (
            mock.patch.object(b, "show_menu") as menu,
            mock.patch.object(b, "ack_callback"),
            mock.patch.object(b, "send_text") as reply,
            mock.patch.object(b, "pdf_queue", pending),
            mock.patch.object(b.pdf_pages, "download", side_effect=lambda url, path, *_args, **_kw: path.write_text(url)),
            mock.patch.object(b.pdf_pages, "comparison_text", side_effect=[
                ["Начало", "Срок работ истекает 10 мая", "", "Приложения", "Устаревший раздел", "Конец"],
                ["Начало", "Новый раздел", "Срок работ истекает 15 мая", "", "Приложения", "Конец"],
            ]) as extract,
            mock.patch.object(b, "upload_and_send_file", side_effect=capture_report),
        ):
            b.handle(target, "", "pdf_tools", "tools")
            self.assertIn([("🔍 Сравнить два PDF", "pdf_compare")], menu.call_args.args[2])
            b.handle(target, "", "pdf_compare", "compare")
            b.handle({**target, "_files": files[:1]}, "")
            b.handle(target, "", "pdf_compare_run", "early")
            self.assertTrue(pending.empty())
            b.handle({**target, "_files": files[1:]}, "")
            self.assertIn("два PDF", reply.call_args.args[1])
            b.handle({**target, "_files": files[1:2]}, "")
            b.handle(target, "", "pdf_merge_run", "wrong-operation")
            self.assertTrue(pending.empty())
            b.handle(target, "", "pdf_compare_run", "compare-run")
            job = pending.get_nowait()
            with mock.patch.object(pending, "get", side_effect=[job, KeyboardInterrupt]):
                with self.assertRaises(KeyboardInterrupt):
                    b.pdf_worker()

        self.assertEqual([call.args[0].name for call in extract.call_args_list], ["input-1.pdf", "input-2.pdf"])
        recipient, report, caption = sent[0]
        self.assertEqual(recipient, target)
        self.assertIn("Текст изменился — 1", caption)
        self.assertIn("Добавленные страницы (новый PDF): 2", report)
        self.assertIn("Удалённые страницы (старый PDF): 5", report)
        self.assertIn("Страница 2 → 3", report)
        self.assertIn("Страница 3 → 4", report)
        self.assertIsNone(b.get_session(target).pdf_merge)

    def test_pdf_compression_returns_only_a_smaller_copy(self):
        target = {"user_id": 42}
        file = {"filename": "scan.pdf", "payload": {"url": "https://fu.oneme.ru/scan.pdf"}, "size": 4096}
        pending = queue.Queue()

        def compress(source, result):
            self.assertEqual(source.stat().st_size, 4096)
            if compresses:
                result.write_bytes(bytes(1024))
            return compresses

        with (
            mock.patch.object(b, "show_menu") as menu,
            mock.patch.object(b, "send_text") as reply,
            mock.patch.object(b, "ack_callback"),
            mock.patch.object(b, "pdf_queue", pending),
            mock.patch.object(b.pdf_pages, "download", side_effect=lambda _url, path, _token: path.write_bytes(bytes(4096))),
            mock.patch.object(b.pdf_pages, "compress_file", side_effect=compress),
            mock.patch.object(b, "upload_and_send_file") as upload,
        ):
            b.handle(target, "", "pdf_tools", "pdf-tools")
            self.assertIn([("🗜️ Сжать PDF", "pdf_compress")], menu.call_args.args[2])
            b.handle(target, "", "pdf_compress", "compress")
            self.assertIn("один PDF-файл", menu.call_args.args[1])
            for compresses in (True, False):
                b.handle({**target, "_files": [file]}, "")
                job = pending.get_nowait()
                with mock.patch.object(pending, "get", side_effect=[job, KeyboardInterrupt]):
                    with self.assertRaises(KeyboardInterrupt):
                        b.pdf_worker()

        upload.assert_called_once()
        self.assertEqual(b.target_params(upload.call_args.args[0]), {"user_id": 42})
        self.assertEqual(upload.call_args.args[1].name, "compressed.pdf")
        self.assertIn("Было 4,0 КБ, стало 1,0 КБ", upload.call_args.args[2])
        self.assertIn("Исходный PDF — 4,0 КБ", reply.call_args.args[1])

    def test_vacation_periods_use_a_unique_roster_match_in_a_private_chat(self):
        admin = {"user_id": 42}
        employee = {"user_id": 100}
        other = {"user_id": 101}
        name = "Иванов Семён Иванович"
        schedule = {
            "year": 2027,
            "employees": {
                b.employee_registry.name_key(name): {
                    "name": name,
                    "periods": [["2027-03-09", "2027-03-12"], ["2027-06-01", "2027-06-01"]],
                },
            },
        }
        with tempfile.TemporaryDirectory() as temp:
            path = b.Path(temp) / "vacations.json"
            path.write_text(json.dumps(schedule), encoding="utf-8")
            with (
                mock.patch.object(b.vacation_schedule, "SCHEDULE_FILE", path),
                mock.patch.object(b.employee_registry, "DATABASE", b.Path(temp) / "employees.sqlite3"),
                mock.patch.object(b, "ALLOWED_USERS_FILE", b.Path(temp) / "allowed.json"),
                mock.patch.object(b, "show_menu") as show_menu,
                mock.patch.object(b, "send_text") as send_text,
            ):
                b.save_allowed_users({"100", "101"})
                b.employee_registry.replace_roster(name)
                b.handle(employee, "", "vacation")
                self.assertIn("«Получить ID»", show_menu.call_args.args[1])
                b.handle(employee, f"/vacation_link 100 {name}")
                send_text.assert_called_with(employee, "Команда доступна администратору.")
                b.handle(employee, "/myid")
                b.handle(employee, "иванов семен иванович")
                b.handle(employee, "", "vacation")
                message = show_menu.call_args.args[1]
                self.assertIn("09.03.2027 – 12.03.2027", message)
                self.assertIn("• 01.06.2027", message)
                b.handle(other, "/myid")
                b.handle(other, name)
                self.assertIn("требует проверки", send_text.call_args.args[1])
                b.handle(other, "", "vacation")
                self.assertNotIn("09.03.2027", show_menu.call_args.args[1])
                b.handle({"user_id": 100, "chat_id": 7}, "/vacation")
                self.assertIn("личном чате", send_text.call_args.args[1])
                b.handle(admin, "/vacation_unlink 100")
                b.handle(employee, "/vacation")
                self.assertNotIn("09.03.2027", show_menu.call_args.args[1])
                b.handle(admin, f"/vacation_link 100 {name}")
                b.handle(employee, "/vacation")
                self.assertIn("09.03.2027 – 12.03.2027", show_menu.call_args.args[1])

    def test_consultant_routes_private_question_and_displays_answer(self):
        requests = queue.Queue()
        target = {"chat_id": 7, "user_id": 42, "_private_chat": True}
        question = "Какая должна быть толщина кладки?"
        answer = "Уточните материал кладки и назначение стены."

        with (
            mock.patch.object(b.gigachat, "AUTH_KEY", "test-key"),
            mock.patch.object(b, "consultation_queue", requests),
            mock.patch.object(b, "show_menu") as show_menu,
            mock.patch.object(b.gigachat.GigaChat, "answer", return_value=answer) as complete,
        ):
            b.handle(target, "", "consultant")
            b.handle(target, question)
            queued = requests.get_nowait()
            with mock.patch.object(requests, "get", side_effect=[queued, KeyboardInterrupt]):
                with self.assertRaises(KeyboardInterrupt):
                    b.consultation_worker()

            complete.assert_called_once_with([{"role": "user", "content": question}])
            show_menu.assert_called_with(target, answer, b.CONSULTATION_BUTTONS)
            self.assertFalse(b.get_session(target).consultation.pending)
            b.handle(target, "/start")
            self.assertIsNone(b.get_session(target).consultation)

    def test_consultant_does_not_send_group_messages(self):
        target = {"chat_id": 7, "user_id": 42}
        with (
            mock.patch.object(b.gigachat, "AUTH_KEY", "test-key"),
            mock.patch.object(b, "show_menu") as show_menu,
            mock.patch.object(b.consultation_queue, "put_nowait") as enqueue,
        ):
            b.handle(target, "", "consultant")
            self.assertIn("личный чат", show_menu.call_args.args[1])
            b.handle(target, "Вопрос из группы")
            enqueue.assert_not_called()

    def test_employee_registration_and_admin_export(self):
        admin = {"user_id": 42}
        employee = {"user_id": 100}

        def verify_export(target, path, _caption):
            self.assertEqual(target, admin)
            self.assertEqual(path.name, "employees.xlsx")
            with zipfile.ZipFile(path) as workbook:
                sheet = workbook.read("xl/worksheets/sheet1.xml").decode()
            self.assertIn("Совпало по ФИО", sheet)
            self.assertIn("ID не получен", sheet)
            self.assertIn("Иванов Семён Иванович", sheet)
            self.assertIn("100", sheet)

        with (
            tempfile.TemporaryDirectory() as temp,
            mock.patch.object(b.employee_registry, "DATABASE", b.Path(temp) / "employees.sqlite3"),
            mock.patch.object(b, "ALLOWED_USERS_FILE", b.Path(temp) / "allowed.json"),
            mock.patch.object(b, "show_menu") as show_menu,
            mock.patch.object(b, "send_text") as send_text,
            mock.patch.object(b, "upload_and_send_file", side_effect=verify_export) as upload,
        ):
            b.handle(admin, "/employee_roster")
            b.handle(admin, "Иванов Семён Иванович\nПетров Пётр Петрович")
            b.handle({**employee, "chat_id": 7, "_private_chat": True}, "", "employee_id")
            self.assertIn("фамилию", send_text.call_args.args[1])
            b.sessions.clear()
            b.handle(employee, "Неизвестный Пользователь")
            self.assertIn("ФИО нет в списке", send_text.call_args.args[1])
            self.assertEqual(len(b.employee_registry.registered_rows()), 1)
            b.handle(employee, "иванов семен иванович")
            self.assertIn("MAX ID: 100", send_text.call_args.args[1])
            self.assertFalse(b.employee_registry.registration_pending("100", int(b.time.time())))
            self.assertFalse(b.is_allowed(employee))
            b.handle(employee, "/employees")
            upload.assert_not_called()
            send_text.assert_called_with(employee, "Команда доступна администратору.")

            b.handle(admin, "/employees")
            upload.assert_called_once()
            rows = b.employee_registry.comparison_rows()
            self.assertEqual(len(rows), 3)
            self.assertNotIn("Неизвестный Пользователь", [row[0] for row in rows])

    def test_registry_rejects_group_and_invalid_roster(self):
        admin = {"user_id": 42}
        with (
            tempfile.TemporaryDirectory() as temp,
            mock.patch.object(b.employee_registry, "DATABASE", b.Path(temp) / "employees.sqlite3"),
            mock.patch.object(b, "show_menu") as show_menu,
            mock.patch.object(b, "send_text"),
        ):
            b.handle({"user_id": 100, "chat_id": 7}, "/myid")
            self.assertFalse(b.employee_registry.DATABASE.exists())
            b.handle(admin, "/employee_roster")
            b.handle(admin, "Петров Пётр Петрович")
            b.handle(admin, "/employee_roster")
            b.handle(admin, "Иванов Иван Иванович\n1234567")
            self.assertIn("Строка 2", show_menu.call_args.args[1])
            self.assertEqual(b.employee_registry.comparison_rows()[1], ["Петров Пётр Петрович", "", "ID не получен"])

    def test_gigachat_exchanges_auth_key_and_reuses_access_token(self):
        client = b.gigachat.GigaChat()
        messages = [{"role": "user", "content": "Вопрос"}]
        completion = {"choices": [{"message": {"content": "Ответ"}}]}
        expires_at = 1100 * 1000
        with (
            mock.patch.object(b.gigachat, "AUTH_KEY", "test-key"),
            mock.patch.object(b.gigachat.time, "time", return_value=1000),
            mock.patch.object(client, "request", side_effect=[
                {"access_token": "test-token", "expires_at": expires_at}, completion, completion,
            ]) as send,
        ):
            self.assertEqual(client.answer(messages), "Ответ")
            self.assertEqual(client.answer(messages), "Ответ")

        oauth, first_answer, second_answer = [call.args for call in send.call_args_list]
        self.assertEqual(oauth[0], b.gigachat.OAUTH_URL)
        self.assertEqual(oauth[2]["Authorization"], "Basic test-key")
        for url, body, headers in (first_answer, second_answer):
            self.assertEqual(url, b.gigachat.COMPLETIONS_URL)
            self.assertEqual(headers["Authorization"], "Bearer test-token")
            self.assertEqual(json.loads(body)["messages"][1:], messages)

    def test_current_callback_edits_menu_without_deleting_it(self):
        b.sessions.clear()
        b.sessions["42"] = b.Session(menu_message_id="menu-1")
        calls = []

        def fake_request(method, path, params=None, body=None):
            calls.append((method, path, params))
            return {"success": True}

        with mock.patch.object(b, "request", side_effect=fake_request):
            with mock.patch.object(b, "ack_callback"):
                with mock.patch.object(b.time, "sleep"):
                    b.handle({"user_id": 42}, "", "period", "cb1", "menu-1")

        self.assertEqual(calls, [("PUT", "/messages", {"message_id": "menu-1"})])
        self.assertEqual(b.sessions["42"].menu_message_id, "menu-1")

    def test_stale_callback_does_not_change_current_menu(self):
        b.sessions.clear()
        b.sessions["42"] = b.Session(menu_message_id="new-menu", step="confirm")

        with mock.patch.object(b, "request") as req:
            with mock.patch.object(b, "ack_callback") as ack:
                b.handle({"user_id": 42}, "", "period", "cb1", "old-menu")

        req.assert_not_called()
        ack.assert_called_once_with("cb1")
        self.assertEqual(b.sessions["42"].step, "confirm")

    def test_extract_callback_target_from_recipient(self):
        target, text, payload, callback_id, _source_message_id = b.extract_event(
            {
                "update_type": "message_callback",
                "callback": {"callback_id": "cb1", "payload": "week", "user": {"user_id": 42}},
                "message": {"recipient": {"chat_id": 7}, "body": {"text": "old"}},
            }
        )

        self.assertEqual(target, {"chat_id": 7, "user_id": 42})
        self.assertEqual(text, "old")
        self.assertEqual(payload, "week")
        self.assertEqual(callback_id, "cb1")

    def test_extract_nested_message_callback(self):
        target, text, payload, callback_id, _source_message_id = b.extract_event(
            {
                "update_type": "message_callback",
                "message_callback": {
                    "callback": {"callback_id": "cb1", "payload": "week", "user": {"user_id": 42}},
                    "message": {"recipient": {"chat_id": 7}, "body": {"text": "old"}},
                },
            }
        )

        self.assertEqual(target, {"chat_id": 7, "user_id": 42})
        self.assertEqual(text, "old")
        self.assertEqual(payload, "week")
        self.assertEqual(callback_id, "cb1")

    def test_extract_callback_prefers_clicking_user_over_bot_sender(self):
        target, text, payload, callback_id, _source_message_id = b.extract_event(
            {
                "update_type": "message_callback",
                "callback": {"callback_id": "cb1", "payload": "week", "user": {"user_id": 42}},
                "message": {
                    "sender": {"user_id": 1, "is_bot": True},
                    "recipient": {"user_id": 42},
                    "body": {"text": "old"},
                },
            }
        )

        self.assertEqual(target, {"user_id": 42})
        self.assertEqual(text, "old")
        self.assertEqual(payload, "week")
        self.assertEqual(callback_id, "cb1")

    def test_extract_bot_started_as_start(self):
        target, text, payload, callback_id, _source_message_id = b.extract_event(
            {"update_type": "bot_started", "chat_id": 7, "user": {"user_id": 42}}
        )

        self.assertEqual(target, {"chat_id": 7, "user_id": 42})
        self.assertEqual(text, "/start")
        self.assertEqual(payload, "")
        self.assertEqual(callback_id, "")

    def test_extract_contact_from_message(self):
        target, text, payload, callback_id, _source_message_id = b.extract_event(
            {
                "update_type": "message_created",
                "message": {
                    "sender": {"user_id": 100},
                    "recipient": {"chat_id": 7},
                    "contact": {"phone": "+79990000000", "first_name": "Ivan"},
                    "body": {"text": ""},
                },
            }
        )

        self.assertEqual(target["_contact"]["phone"], "+79990000000")
        self.assertEqual(target["user_id"], 100)
        self.assertEqual(target["chat_id"], 7)
        self.assertEqual(text, "")
        self.assertEqual(payload, "")
        self.assertEqual(callback_id, "")

    def test_callback_action_survives_answer_failure(self):
        b.sessions.clear()
        shown = []
        with mock.patch.object(b, "ack_callback", side_effect=RuntimeError("answer failed")):
            with mock.patch.object(b, "show_menu", side_effect=lambda target, text, buttons: shown.append(text)):
                b.handle({"user_id": 42}, "", "month", "cb1")

        self.assertEqual(b.sessions["42"].step, "month_court")
        self.assertIn("Выберите суд", shown[-1])

    def test_callback_ack_happens_before_action(self):
        b.sessions.clear()
        calls = []
        with mock.patch.object(b, "show_menu", side_effect=lambda *args: calls.append("show")):
            with mock.patch.object(b, "ack_callback", side_effect=lambda callback_id: calls.append("ack")):
                b.handle({"user_id": 42}, "", "month", "cb1")

        self.assertEqual(calls, ["ack", "show"])

    def test_duplicate_callback_id_is_ignored(self):
        b.sessions.clear()
        shown = []

        with mock.patch.object(b, "show_menu", side_effect=lambda _target, text, _buttons: shown.append(text)):
            with mock.patch.object(b, "ack_callback"):
                b.handle({"user_id": 42}, "", "month", "cb1")
                b.handle({"user_id": 42}, "", "period", "cb1")

        self.assertEqual(len(shown), 1)
        self.assertEqual(b.sessions["42"].step, "month_court")

    def test_new_period_clears_previous_court(self):
        b.sessions.clear()
        b.sessions["42"] = b.Session(court="salehardsky--ynao.sudrf.ru")

        with mock.patch.object(b, "show_menu"):
            with mock.patch.object(b, "ack_callback"):
                b.handle({"user_id": 42}, "", "month", "cb1")

        self.assertIsNone(b.sessions["42"].court)

    def test_answer_callback_uses_notification(self):
        with mock.patch.object(b, "request") as req:
            b.answer_callback("cb1", "OK")

        req.assert_called_once_with("POST", "/answers", {"callback_id": "cb1"}, {"notification": "OK"})

    def test_upload_waits_longer_for_attachment_processing(self):
        calls = []

        def fake_request(method, path, params=None, body=None):
            calls.append((method, path, params))
            if path == "/uploads":
                return {"url": "https://upload.test"}
            if len([call for call in calls if call[1] == "/messages"]) < 5:
                raise RuntimeError("attachment.not.ready")
            return {"message": {"body": {"mid": "file-1"}}}

        with tempfile.NamedTemporaryFile() as tmp:
            tmp.write(b"report")
            tmp.flush()
            with mock.patch.object(b, "request", side_effect=fake_request):
                with mock.patch.object(b, "multipart_upload", return_value={"token": "file"}):
                    with mock.patch.object(b.time, "sleep") as sleep:
                        b.upload_and_send_file({"user_id": 42}, b.Path(tmp.name), "Excel")

        self.assertEqual([call.args[0] for call in sleep.call_args_list[:5]], [1, 2, 4, 8, 16])

    def test_all_button_payloads_route_to_non_fallback(self):
        b.sessions.clear()
        target = {"user_id": 42}
        b.sessions["42"] = b.Session(date_from=dt.date(2026, 7, 20), date_to=dt.date(2026, 7, 26))
        payloads = {
            payload
            for keyboard_rows in (b.main_buttons(target), b.administrative_buttons(), b.period_buttons(), b.court_buttons("court"), b.confirm_buttons())
            for row in keyboard_rows
            for _, payload in row
        }
        shown = []

        def show_menu(_target, text, _buttons):
            shown.append(text)

        def send_text(target, text, buttons):
            show_menu(target, text, buttons)
            return {}

        with (
            tempfile.TemporaryDirectory() as temp,
            mock.patch.object(b.employee_registry, "DATABASE", b.Path(temp) / "employees.sqlite3"),
            mock.patch.object(b, "show_menu", side_effect=show_menu),
            mock.patch.object(b, "send_text", side_effect=send_text),
            mock.patch.object(b.polls, "list_polls", return_value=[]),
        ):
            with mock.patch.object(b, "ack_callback"):
                with mock.patch.object(b, "start_job", side_effect=lambda *args: b.Job("j1", target, args[1], args[2], args[3], b.Path("out"))):
                    for i, payload in enumerate(sorted(payloads)):
                        shown.clear()
                        b.handle(target, "", payload, f"cb{i}")
                        self.assertTrue(shown, payload)
                        self.assertNotEqual(shown[-1], "Выберите действие.", payload)

    def test_poll_subscribes_to_start_and_buttons(self):
        calls = []

        def fake_request(_method, _path, params, **_kwargs):
            calls.append(params)
            raise KeyboardInterrupt

        with mock.patch.object(b, "request", side_effect=fake_request):
            with self.assertRaises(KeyboardInterrupt):
                b.poll()

        self.assertEqual(calls[0]["types"], "bot_started,message_created,message_callback")

    def test_stale_court_button_without_period_asks_for_period(self):
        b.sessions.clear()
        shown = []
        with mock.patch.object(b, "show_menu", side_effect=lambda _target, text, _buttons: shown.append(text)):
            with mock.patch.object(b, "ack_callback") as ack:
                b.handle({"user_id": 42}, "", "court:all", "cb1")

        ack.assert_called_once_with("cb1")
        self.assertEqual(b.sessions["42"].step, "period")
        self.assertEqual(shown[-1], "Сначала выберите период выгрузки.")

    def test_stale_confirm_button_without_period_does_not_start_job(self):
        b.sessions.clear()
        shown = []
        with mock.patch.object(b, "show_menu", side_effect=lambda _target, text, _buttons: shown.append(text)):
            with mock.patch.object(b, "ack_callback") as ack:
                with mock.patch.object(b, "start_job") as start_job:
                    b.handle({"user_id": 42}, "", "run_confirm", "cb1")

        ack.assert_called_once_with("cb1")
        start_job.assert_not_called()
        self.assertEqual(b.sessions["42"].step, "period")
        self.assertEqual(shown[-1], "Сначала выберите период выгрузки.")

    def test_run_confirm_does_not_start_second_job_while_running(self):
        b.sessions.clear()
        b.sessions["42"] = b.Session(
            step="running",
            date_from=dt.date(2026, 7, 20),
            date_to=dt.date(2026, 7, 26),
        )
        shown = []

        with mock.patch.object(b, "show_menu", side_effect=lambda _target, text, _buttons: shown.append(text)):
            with mock.patch.object(b, "ack_callback"):
                with mock.patch.object(b, "start_job") as start_job:
                    b.handle({"user_id": 42}, "", "run_confirm", "cb1")

        start_job.assert_not_called()
        self.assertEqual(shown[-1], "Выгрузка уже выполняется.")

    def test_start_job_allows_45_days(self):
        b.sessions.clear()
        target = {"user_id": 42}
        start = dt.date(2026, 1, 1)
        old_max_days = b.MAX_DAYS
        b.MAX_DAYS = 45
        try:
            job = b.start_job(target, start, start + dt.timedelta(days=44), None)
            with self.assertRaises(ValueError):
                b.start_job(target, start, start + dt.timedelta(days=45), None)
        finally:
            b.MAX_DAYS = old_max_days
            b.jobs.pop(job.id, None)

        self.assertEqual(job.date_to, dt.date(2026, 2, 14))

    def test_done_message_mentions_future_empty_period(self):
        job = b.Job("j1", {"user_id": 42}, dt.date.today(), dt.date.today() + dt.timedelta(days=1), None, b.Path("out"))

        self.assertIn("расписание могло быть еще не опубликовано", b.done_message(job))

    def test_worker_uses_configured_export_timeout(self):
        class Queue:
            def __init__(self, job):
                self.job = job

            def get(self):
                if self.job:
                    job, self.job = self.job, None
                    return job
                raise KeyboardInterrupt

            def task_done(self):
                pass

        job = b.Job("j1", {"user_id": 42}, dt.date(2026, 1, 1), dt.date(2026, 1, 31), None, b.Path("out"))
        old_timeout = b.EXPORT_TIMEOUT_SECONDS
        b.EXPORT_TIMEOUT_SECONDS = 123
        try:
            with mock.patch.object(b, "job_queue", Queue(job)):
                with mock.patch.object(b, "show_menu"):
                    with mock.patch.object(b, "upload_and_send_file"):
                        with mock.patch.object(b.subprocess, "run", return_value=mock.Mock(returncode=0, stdout="rows=0\n", stderr="")) as run:
                            with self.assertRaises(KeyboardInterrupt):
                                b.worker()
        finally:
            b.EXPORT_TIMEOUT_SECONDS = old_timeout

        self.assertEqual(run.call_args.kwargs["timeout"], 123)

    def test_worker_uses_configured_http_timeout(self):
        class Queue:
            def __init__(self, job):
                self.job = job

            def get(self):
                if self.job:
                    job, self.job = self.job, None
                    return job
                raise KeyboardInterrupt

            def task_done(self):
                pass

        job = b.Job("j1", {"user_id": 42}, dt.date(2026, 1, 1), dt.date(2026, 1, 31), None, b.Path("out"))
        old_http_timeout = b.HTTP_TIMEOUT_SECONDS
        b.HTTP_TIMEOUT_SECONDS = 25
        try:
            with mock.patch.object(b, "job_queue", Queue(job)):
                with mock.patch.object(b, "show_menu"):
                    with mock.patch.object(b, "upload_and_send_file"):
                        with mock.patch.object(b.subprocess, "run", return_value=mock.Mock(returncode=0, stdout="rows=0\n", stderr="")) as run:
                            with self.assertRaises(KeyboardInterrupt):
                                b.worker()
        finally:
            b.HTTP_TIMEOUT_SECONDS = old_http_timeout

        self.assertIn("25", run.call_args.args[0])

    def test_worker_sends_empty_report_when_export_has_only_log_errors(self):
        class Queue:
            def __init__(self, job):
                self.job = job

            def get(self):
                if self.job:
                    job, self.job = self.job, None
                    return job
                raise KeyboardInterrupt

            def task_done(self):
                pass

        with tempfile.TemporaryDirectory() as tmp:
            outdir = b.Path(tmp)
            for name in ("report.xlsx", "report.pdf", "report.html", "report.csv"):
                (outdir / name).write_text("report", encoding="utf-8")
            (outdir / "run_log.csv").write_text("Суд,Дата,URL,Ошибка,Детали\n" + "x" * 80, encoding="utf-8")
            job = b.Job("j1", {"user_id": 42}, dt.date(2026, 8, 14), dt.date(2026, 8, 21), None, outdir)
            uploads = []

            with mock.patch.object(b, "job_queue", Queue(job)):
                with mock.patch.object(b, "show_menu"):
                    with mock.patch.object(b, "upload_and_send_file", side_effect=lambda _target, path, caption: uploads.append((path.name, caption))):
                        with mock.patch.object(b.subprocess, "run", return_value=mock.Mock(returncode=2, stdout="rows=0\n", stderr="")):
                            with self.assertRaises(KeyboardInterrupt):
                                b.worker()

        self.assertEqual(job.status, "done")
        self.assertEqual(job.error, "")
        self.assertIn(("report.xlsx", "Excel-отчет"), uploads)
        self.assertIn(("run_log.csv", "Лог выполнения"), uploads)

    def test_worker_reuses_final_menu_after_completion(self):
        class Queue:
            def __init__(self, job):
                self.job = job

            def get(self):
                if self.job:
                    job, self.job = self.job, None
                    return job
                raise KeyboardInterrupt

            def task_done(self):
                pass

        b.sessions.clear()
        b.sessions["42"] = b.Session(menu_message_id="old")
        job = b.Job("j1", {"user_id": 42}, dt.date(2026, 1, 1), dt.date(2026, 1, 1), None, b.Path("/tmp/no-files"))
        calls = []

        def fake_request(method, path, params=None, body=None):
            calls.append((method, path, params))
            return {"success": True, "message": {"body": {"mid": "new"}}}

        with mock.patch.object(b, "job_queue", Queue(job)):
            with mock.patch.object(b, "request", side_effect=fake_request):
                with mock.patch.object(b.time, "sleep"):
                    with mock.patch.object(b.subprocess, "run", return_value=mock.Mock(returncode=0, stdout="rows=0\n", stderr="")):
                        with self.assertRaises(KeyboardInterrupt):
                            b.worker()

        self.assertEqual(calls[0][0], "PUT")
        self.assertEqual(calls[-1], ("PUT", "/messages", {"message_id": "old"}))

    def test_worker_continues_when_final_menu_fails(self):
        class Queue:
            def __init__(self, jobs):
                self.jobs = list(jobs)

            def get(self):
                if self.jobs:
                    return self.jobs.pop(0)
                raise KeyboardInterrupt

            def task_done(self):
                pass

        first = b.Job("j1", {"user_id": 42}, dt.date(2026, 1, 1), dt.date(2026, 1, 1), None, b.Path("/tmp/no-files"))
        second = b.Job("j2", {"user_id": 42}, dt.date(2026, 1, 2), dt.date(2026, 1, 2), None, b.Path("/tmp/no-files"))
        calls = []

        def fake_show_menu(*_args):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("MAX unavailable")

        with mock.patch.object(b, "job_queue", Queue([first, second])):
            with mock.patch.object(b, "show_menu", side_effect=fake_show_menu):
                with mock.patch.object(b.subprocess, "run", return_value=mock.Mock(returncode=0, stdout="rows=0\n", stderr="")):
                    with self.assertRaises(KeyboardInterrupt):
                        b.worker()

        self.assertEqual(first.status, "done")
        self.assertEqual(second.status, "done")
        self.assertEqual(len(calls), 2)

    def test_worker_continues_after_one_file_upload_fails(self):
        class Queue:
            def __init__(self, job):
                self.job = job

            def get(self):
                if self.job:
                    job, self.job = self.job, None
                    return job
                raise KeyboardInterrupt

            def task_done(self):
                pass

        with tempfile.TemporaryDirectory() as tmp:
            outdir = b.Path(tmp)
            for name in ("report.xlsx", "report.pdf", "report.csv"):
                (outdir / name).write_text("report", encoding="utf-8")
            job = b.Job("j1", {"user_id": 42}, dt.date(2026, 1, 1), dt.date(2026, 1, 1), None, outdir)
            uploads = []

            def fake_upload(_target, path, _caption):
                uploads.append(path.name)
                if path.name == "report.xlsx":
                    raise RuntimeError("upload failed")

            with mock.patch.object(b, "job_queue", Queue(job)):
                with mock.patch.object(b, "show_menu"):
                    with mock.patch.object(b, "upload_and_send_file", side_effect=fake_upload):
                        with mock.patch.object(b.subprocess, "run", return_value=mock.Mock(returncode=0, stdout="rows=1\n", stderr="")):
                            with self.assertRaises(KeyboardInterrupt):
                                b.worker()

        self.assertEqual(job.status, "done")
        self.assertEqual(uploads, ["report.xlsx", "report.pdf", "report.csv"])

    def test_worker_posts_error_menu_even_when_log_upload_fails(self):
        class Queue:
            def __init__(self, job):
                self.job = job

            def get(self):
                if self.job:
                    job, self.job = self.job, None
                    return job
                raise KeyboardInterrupt

            def task_done(self):
                pass

        with tempfile.TemporaryDirectory() as tmp:
            outdir = b.Path(tmp)
            (outdir / "run_log.csv").write_text("log", encoding="utf-8")
            b.sessions.clear()
            b.sessions["42"] = b.Session(menu_message_id="old")
            job = b.Job("j1", {"user_id": 42}, dt.date(2026, 1, 1), dt.date(2026, 1, 1), None, outdir)
            calls = []

            with mock.patch.object(b, "job_queue", Queue(job)):
                with mock.patch.object(b, "show_menu", side_effect=lambda _target, text, _buttons: calls.append(text)):
                    with mock.patch.object(b, "upload_and_send_file", side_effect=RuntimeError("log upload failed")):
                        with mock.patch.object(b.subprocess, "run", return_value=mock.Mock(returncode=1, stdout="", stderr="boom")):
                            with self.assertRaises(KeyboardInterrupt):
                                b.worker()

        self.assertIn("Выгрузка не завершилась: boom", calls[0])

    def test_poll_survives_update_request_error(self):
        calls = []

        def fake_request(_method, _path, params, **_kwargs):
            calls.append(params)
            if len(calls) == 1:
                raise RuntimeError("temporary")
            raise KeyboardInterrupt

        with mock.patch.object(b, "request", side_effect=fake_request):
            with mock.patch.object(b.time, "sleep") as sleep:
                with self.assertRaises(KeyboardInterrupt):
                    b.poll()

        sleep.assert_called_once_with(5)
        self.assertEqual(len(calls), 2)

    def test_main_starts_configured_worker_count(self):
        old_count = b.WORKER_COUNT
        b.WORKER_COUNT = 3
        try:
            with mock.patch.object(b.gigachat, "AUTH_KEY", ""), mock.patch.object(b.threading, "Thread") as thread_cls:
                with mock.patch.object(b, "poll", side_effect=KeyboardInterrupt):
                    with mock.patch.object(b.sys, "argv", ["max_bot.py", "--poll"]):
                        with self.assertRaises(KeyboardInterrupt):
                            b.main()
        finally:
            b.WORKER_COUNT = old_count

        self.assertEqual(thread_cls.call_count, 12)
        self.assertEqual(thread_cls.call_args_list.count(mock.call(target=b.inspector_worker, daemon=True)), 2)
        thread_cls.assert_any_call(target=b.report_delivery_worker, daemon=True)
        thread_cls.assert_any_call(target=b.pdf_worker, daemon=True)
        thread_cls.assert_any_call(target=b.excel_worker, daemon=True)
        thread_cls.assert_any_call(target=b.case_lookup_worker, daemon=True)
        thread_cls.assert_any_call(target=b.case_tracking_worker, daemon=True)
        thread_cls.assert_any_call(target=b.poll_worker, daemon=True)
        thread_cls.assert_any_call(target=b.vacation_reminder_worker, daemon=True)

    def test_vacation_reminder_sends_to_approved_employee_once_and_retries(self):
        names = {100: "Иванов Семён Иванович", 101: "Петров Пётр Петрович"}
        schedule = {
            "year": 2027,
            "employees": {
                b.employee_registry.name_key(name): {
                    "name": name,
                    "periods": [["2027-03-09", "2027-03-12"], ["2027-07-26", "2027-09-03"]],
                }
                for name in names.values()
            },
        }
        local_time = dt.datetime(2027, 2, 23, 9, tzinfo=b.ZoneInfo("Asia/Yekaterinburg"))
        with tempfile.TemporaryDirectory() as temp:
            path = b.Path(temp) / "vacations.json"
            path.write_text(json.dumps(schedule), encoding="utf-8")
            with (
                mock.patch.object(b.vacation_schedule, "SCHEDULE_FILE", path),
                mock.patch.object(b.employee_registry, "DATABASE", b.Path(temp) / "employees.sqlite3"),
                mock.patch.object(b, "ALLOWED_USERS_FILE", b.Path(temp) / "allowed.json"),
                mock.patch.object(b, "send_text", side_effect=[TimeoutError(), {"success": True}]) as send,
                mock.patch.object(b.time, "time", return_value=int(local_time.timestamp())) as clock,
            ):
                b.save_allowed_users({"100"})
                b.employee_registry.replace_roster("\n".join(names.values()))
                for user_id, name in names.items():
                    b.employee_registry.save_registration(str(user_id), name)

                b.send_due_vacation_reminders(local_time - dt.timedelta(days=1))
                b.send_due_vacation_reminders(local_time.replace(hour=8, minute=59))
                send.assert_not_called()
                b.send_due_vacation_reminders(local_time)
                b.send_due_vacation_reminders(local_time + dt.timedelta(minutes=1))
                self.assertEqual(send.call_count, 1)

                clock.return_value += max(300, b.HTTP_TIMEOUT_SECONDS + 60)
                b.send_due_vacation_reminders(local_time + dt.timedelta(minutes=5))
                b.send_due_vacation_reminders(local_time + dt.timedelta(days=1))
                self.assertEqual(send.call_count, 2)
                self.assertEqual(send.call_args.args[0], {"user_id": "100"})
                self.assertIn("09.03.2027 – 12.03.2027", send.call_args.args[1])

    def test_save_weekly_chat_writes_chat_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = b.Path(tmp) / "weekly-chat-id"
            with mock.patch.object(b, "WEEKLY_CHAT_ID_FILE", path):
                self.assertTrue(b.save_weekly_chat({"chat_id": 777, "user_id": 42}))
                self.assertEqual(path.read_text(encoding="utf-8"), "chat:777")
                self.assertTrue(b.save_weekly_chat({"user_id": 42}))
                self.assertEqual(path.read_text(encoding="utf-8"), "user:42")


if __name__ == "__main__":
    unittest.main()
