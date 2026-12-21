import json
import os
import unittest
from datetime import datetime
from unittest.mock import patch

import assignments as a
import execution_board as board
import okr_function


class Base:
    def __init__(self):
        self.rows = {
            a.EMPLOYEES: [
                {"_id": "manager", "ФИО": "Руководитель тест", "Идентификатор МАКС": "17"},
                {"_id": "person", "ФИО": "Исполнитель тест", "Управление": [{"row_id": "unit"}]},
            ],
            a.UNITS: [
                {"_id": "unit", "Название": "Второе ТУ / Отдел"},
                {"_id": "unit2", "Название": "Третье ТУ"},
            ],
            a.TASKS: [
                {"_id": "task", "Поручение": "Вымышленное поручение", "Исполнитель": [{"row_id": "person"}],
                 "Состояние": "В работе", "Срок исполнения": "2026-12-28"},
            ],
            board.REPORTS: [
                {"_id": "rep1", "Поручение": [{"row_id": "task"}], "Вид": "Промежуточный",
                 "Срок отчёта": "2026-12-19", "Проверка": "Ожидается"},
                {"_id": "rep2", "Поручение": [{"row_id": "task"}], "Вид": "Итоговый",
                 "Дата сдачи": "2026-12-20", "Проверка": "На доработке", "Замечание": {"text":"Уточнить итог"},
                 "Ссылка РСЭД": "https://private.example", "Файлы": ["не передавать"]},
            ],
        }
    def list_rows(self, table):
        return self.rows[table]


class ExecutionBoardTest(unittest.TestCase):
    def setUp(self):
        self.base = Base()
        self.now = datetime(2026, 12, 20, 13, tzinfo=a.TIMEZONE)

    def test_reads_reports_independent_status_and_preserves_history(self):
        result = board.project(self.base, {"17"}, {"17"}, self.now)
        data = result["dashboard"]
        task = data["tasks"][0]
        self.assertIn("Третье ТУ", data["units"])
        self.assertEqual(task["unit"], "Второе ТУ / Отдел")
        self.assertGreater(task["due"], data["today"])
        self.assertLess(task["reports"][0]["due"], data["today"])
        self.assertEqual(task["reports"][1]["remark"], "Уточнить итог")
        self.base.rows[board.REPORTS][0].update({"Проверка": "Принят", "Дата сдачи": "2026-12-20"})
        self.base.rows[board.REPORTS].append({"_id": "rep3", "Поручение": ["task"], "Вид": "Итоговый", "Проверка": "Принят",
                                             "Дата сдачи":"2026-12-21"})
        task = board.project(self.base, {"17"}, {"17"}, self.now)["dashboard"]["tasks"][0]
        self.assertEqual(task["state"], "В работе")  # report acceptance is not closure
        self.assertEqual(len(task["reports"]), 3)
        self.assertIn("На доработке", [r["review"] for r in task["reports"]])
        self.assertNotIn("private.example", str(task))
        self.base.rows[a.TASKS][0]["Состояние"] = "Закрыто"
        self.assertEqual(board.project(self.base, {"17"}, {"17"}, self.now)["dashboard"]["tasks"][0]["state"], "Закрыто")

    def test_manager_allowlist_intersects_admitted_and_unique_employee(self):
        self.assertEqual(board.project(self.base, {"17"}, set(), self.now)["viewers"], [])
        self.base.rows[a.EMPLOYEES].append({"_id": "duplicate", "Идентификатор МАКС": "17"})
        self.assertEqual(board.project(self.base, {"17"}, {"17"}, self.now)["viewers"], [])

    def test_lost_report_link_fails_closed(self):
        self.base.rows[board.REPORTS][0]["Поручение"] = ["task","another"]
        with self.assertRaises(ValueError):
            board.project(self.base, {"17"}, {"17"}, self.now)

    def test_endpoint_requires_auth_and_separate_access_and_freshness(self):
        def event(view, raw="hash=test"):
            return {"httpMethod":"POST", "headers":{"Origin":okr_function.ORIGIN},
                    "queryStringParameters":{"view":view}, "body":raw}
        snapshot = board.project(self.base, {"17"}, {"17"}, self.now)
        with patch.dict(os.environ, {"SGSN_OKR_MAX_SIGNING_KEY": "00"*32}), \
                patch.object(okr_function.time, "time", return_value=self.now.timestamp()), \
                patch.object(okr_function, "max_user_id", return_value="17") as auth, \
                patch.object(okr_function, "read_private_object", side_effect=lambda *args:json.dumps(snapshot).encode()) as read:
            self.assertEqual(okr_function.handler(event("execution", "no signature"), None)["statusCode"], 401)
            read.assert_not_called()
            self.assertEqual(okr_function.handler({**event("execution"),"headers":{"Origin":"https://other.invalid"}}, None)["statusCode"],403)
            allowed = okr_function.handler(event("execution_access"), None)
            self.assertEqual(json.loads(allowed["body"]), {"allowed":True})
            payload = okr_function.handler(event("execution"), None)
            self.assertEqual(json.loads(payload["body"])["type"], "execution")
            self.assertNotIn("viewers", json.loads(payload["body"]))
            self.assertEqual(read.call_args.args[1], board.OBJECT)
            auth.return_value = None
            self.assertEqual(okr_function.handler(event("execution"), None)["statusCode"], 401)
            auth.return_value = "18"
            self.assertEqual(okr_function.handler(event("execution"), None)["statusCode"], 403)
            snapshot["checked_at"] -= board.MAX_AGE + 1
            self.assertEqual(okr_function.handler(event("execution"), None)["statusCode"], 503)
            read.reset_mock()
            okr_function.handler(event(""), None)
            self.assertEqual(read.call_args.args[1], okr_function.VIEWERS_OBJECT)


if __name__ == "__main__":
    unittest.main()
