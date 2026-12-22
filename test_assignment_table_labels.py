"""Round-trip the labels present in the new DiTable import."""

from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

import assignments as a
import ditable


class AssignmentTableLabelsTest(TestCase):
    def test_sparse_draft_and_report_labels(self):
        tables = [
            {"name": name, "columns": []}
            for name in (a.UNITS, a.EMPLOYEES, a.TASKS, a.PARTICIPANTS, a.REPORTS)
        ]
        for table in tables:
            aliases = ditable.CARD_LABELS.get(table["name"], {})
            table["columns"] = [
                {"name": value, "key": str(index), "type": "text"}
                for index, value in enumerate(aliases.values())
            ]
        tables[2]["columns"].append({"name": a.TASK_NUMBER, "key": "N", "type": "text"})
        title_label = ditable.CARD_LABELS[a.TASKS]["Поручение"]
        report_label = ditable.CARD_LABELS[a.REPORTS]["Результат"]
        client = ditable.Ditable("fake")
        client.access_token = "fake"
        client.gateway = True

        def request(method, path, _token, body=None):
            if path == "/metadata/":
                return {"metadata": {"tables": deepcopy(tables)}}
            if method == "GET":
                return {"rows": [{"_id": "task", title_label: "Проверка"}]}
            self.assertEqual(body["updates"][0]["row"], {report_label: "Готово"})
            return {"success": True}

        with patch.object(client, "request", side_effect=request):
            [task] = client.list_rows(a.TASKS)
            self.assertEqual(task["Поручение"], "Проверка")
            self.assertIn(a.TASK_NUMBER, task)
            self.assertIsNone(task[a.TASK_NUMBER])
            client.update_rows(a.REPORTS, [{"row_id": "report", "row": {"Результат": "Готово"}}])
