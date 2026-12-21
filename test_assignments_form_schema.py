import copy
import unittest
from urllib.parse import parse_qs, unquote, urlsplit

import assignments
import ditable
from scripts import assignments_form_schema as schema


def column(name, kind, key):
    return {"name": name, "type": kind, "key": key}


def link(name, key, table, target, *, multiple=False):
    return {**column(name, "link", key), "data": {
        "table_id": table, "other_table_id": target, "link_id": f"{table}-{key}",
        "is_multiple": multiple, "display_column_key": "0000",
    }}


class AssignmentBase:
    def __init__(self, *, gateway=True, old_view_api=False, move_after=True):
        self.client = ditable.Ditable("fake")
        self.client.gateway = gateway
        self.client.access_token = "fake-access"
        self.client.base_path = (
            "/api-gateway/api/v2/dtables/base" if gateway else "/dtable-server/api/v1/dtables/base"
        )
        self.client.request = self.request
        self.calls = []
        self.old_view_api = old_view_api
        self.move_after = move_after
        self.fail_column = None
        self.missing_readback = None
        self.tables = {
            assignments.UNITS: [column("Название", "text", "0000")],
            assignments.EMPLOYEES: [
                column("ФИО", "text", "0000"), link("Управление", "dep", "staff", "units"),
            ],
            assignments.TASKS: [
                column("Поручение", "text", "0000"), link("Исполнитель", "exe", "tasks", "staff"),
                link("Участники", "members", "tasks", "members", multiple=True),
                link(assignments.REPORTER, "reporter", "tasks", "members"),
                column("Дата постановки", "date", "date"), column("Срок исполнения", "date", "due"),
                column("Ожидаемый результат", "long-text", "expected"),
                column(assignments.PUBLICATION, "single-select", "pub"),
            ],
            assignments.PARTICIPANTS: [
                column("Назначение", "text", "0000"), link("Поручение", "task", "members", "tasks"),
                link("Сотрудник", "staff", "members", "staff"), column("Роль", "single-select", "role"),
            ],
            assignments.REPORTS: [
                link("Поручение", "task", "reports", "tasks"), link("Участник", "member", "reports", "members"),
            ],
        }
        self.ids = dict(zip(self.tables, ("units", "staff", "tasks", "members", "reports")))
        self.views = {"Базовый вид": {"_id": "0000", "name": "Базовый вид", "type": "table",
                                     "hidden_columns": ["date"], "filters": [{"column_key": "pub"}]}}

    def request(self, method, path, token, body=None):
        if token != "fake-access" or not path.startswith(self.client.base_path + "/"):
            raise AssertionError((method, path))
        self.calls.append((method, path, body))
        url = urlsplit(path.removeprefix(self.client.base_path))
        if method == "GET" and url.path == "/metadata/":
            return {"metadata": {"tables": [{"_id": self.ids[name], "name": name, "columns": copy.deepcopy(cols)}
                                            for name, cols in self.tables.items()]}}
        if method == "POST" and url.path == "/columns/":
            table, field, kind = (body[key] for key in ("table_name", "column_name", "column_type"))
            key = f"key-{field}"
            if kind == "link":
                if body["column_data"] != {"table": assignments.TASKS, "other_table": assignments.EMPLOYEES}:
                    raise AssertionError(body)
                new = link(field, key, self.ids[table], self.ids[assignments.EMPLOYEES], multiple=True)
            else:
                new = column(field, kind, key)
            if self.missing_readback != field:
                self.tables[table].append(new)
            if self.fail_column == field:
                raise TimeoutError("reply lost")
            return new
        if method == "PUT" and url.path == "/columns/" and body.get("op_type") == "move_column":
            cols = self.tables[body["table_name"]]
            old = next(i for i, col in enumerate(cols) if col["key"] == body["column"])
            field = cols.pop(old)
            target = next(i for i, col in enumerate(cols) if col["key"] == body["target_column"])
            cols.insert(target + int(self.move_after), field)
            return {"success": True}
        if url.path.startswith("/views/"):
            if parse_qs(url.query) != {"table_name": [assignments.TASKS]}:
                raise AssertionError(url.query)
            if method == "GET" and url.path == "/views/":
                return {"views": copy.deepcopy(list(self.views.values()))}
            if method == "POST" and url.path == "/views/":
                created = {"_id": "new-view", **body, "filters": []}
                if self.old_view_api:
                    created["hidden_columns"] = []
                self.views[body["name"]] = created
                return copy.deepcopy(created)
            view = self.views[unquote(url.path.removeprefix("/views/").removesuffix("/"))]
            if method == "PUT":
                view.update(body)
            if method in {"GET", "PUT"}:
                return copy.deepcopy(view)
        raise AssertionError((method, path, body))

    def writes(self):
        return [(method, path.removeprefix(self.client.base_path), body)
                for method, path, body in self.calls if method != "GET"]


class AssignmentFormSchemaTest(unittest.TestCase):
    def test_creates_only_the_expected_columns_and_is_idempotent_on_both_routes(self):
        for gateway in (True, False):
            with self.subTest(gateway=gateway):
                base = AssignmentBase(gateway=gateway)
                expected = (*assignments.DIRECT_ROLES, assignments.DIRECT_SYNC, assignments.EXCLUDED)
                self.assertEqual(schema.ensure_schema(base.client), expected)
                self.assertEqual([body["column_name"] for _, _, body in base.writes()], list(expected))
                self.assertEqual([body["column_type"] for _, _, body in base.writes()],
                                 ["link", "link", "link", "text", "text"])
                self.assertEqual([body["table_name"] for _, _, body in base.writes()],
                                 [assignments.TASKS] * 4 + [assignments.PARTICIPANTS])
                self.assertEqual(schema.ensure_schema(base.client), ())
                self.assertEqual(len(base.writes()), 5)

    def test_wrong_legacy_link_and_conflicting_new_column_fail_before_writing(self):
        for change in ("legacy", "different_target", "single", "wrong_type"):
            with self.subTest(change=change):
                base = AssignmentBase()
                tasks = base.tables[assignments.TASKS]
                if change == "legacy":
                    tasks[1]["data"]["other_table_id"] = "reports"
                elif change == "wrong_type":
                    base.tables[assignments.PARTICIPANTS].append(column(assignments.EXCLUDED, "checkbox", "extra"))
                else:
                    tasks.append(link("Ответственные", "extra", "tasks",
                                      "members" if change == "different_target" else "staff",
                                      multiple=change != "single"))
                with self.assertRaises(schema.SchemaError):
                    schema.ensure_schema(base.client)
                self.assertEqual(base.writes(), [])

    def test_confirms_lost_write_response_without_posting_twice(self):
        base = AssignmentBase()
        base.fail_column = "Исполнители"
        self.assertNotIn("Исполнители", schema.ensure_schema(base.client))
        self.assertEqual(schema.ensure_schema(base.client), ())
        self.assertEqual(len(base.writes()), 5)

    def test_does_not_accept_post_response_without_metadata_readback(self):
        base = AssignmentBase()
        base.missing_readback = "Исполнители"
        with self.assertRaisesRegex(schema.SchemaError, "Исполнители"):
            schema.ensure_schema(base.client)
        self.assertEqual(len(base.writes()), 1)

    def test_creates_and_verifies_a_separate_grid_view(self):
        for legacy in (False, True):
            with self.subTest(legacy=legacy):
                base = AssignmentBase(gateway=not legacy, old_view_api=legacy)
                original = copy.deepcopy(base.views)
                schema.ensure_schema(base.client)
                base.calls.clear()
                view = schema.ensure_work_view(base.client)
                self.assertEqual(view["hidden_columns"], ["members", "exe", f"key-{assignments.DIRECT_SYNC}"])
                self.assertEqual(base.views["Базовый вид"], original["Базовый вид"])
                self.assertEqual(schema.ensure_work_view(base.client), view)
                self.assertEqual([method for method, _, _ in base.writes()], ["POST", "PUT"] if legacy else ["POST"])
                if legacy:
                    self.assertEqual(base.writes()[1][-1], {"hidden_columns": view["hidden_columns"]})

    def test_does_not_modify_an_existing_view_with_different_settings(self):
        base = AssignmentBase()
        schema.ensure_schema(base.client)
        base.calls.clear()
        base.views[schema.WORK_VIEW] = {"_id": "used", "name": schema.WORK_VIEW, "type": "table", "hidden_columns": []}
        with self.assertRaises(schema.SchemaError):
            schema.ensure_work_view(base.client)
        self.assertEqual(base.writes(), [])

    def test_arranges_entry_fields_without_replacing_columns(self):
        for move_after in (False, True):
            with self.subTest(move_after=move_after):
                base = AssignmentBase(move_after=move_after)
                schema.ensure_schema(base.client)
                base.calls.clear()
                before = {col["key"]: copy.deepcopy(col) for col in base.tables[assignments.TASKS]}
                schema.arrange_work_columns(base.client)
                ordered = base.tables[assignments.TASKS]
                self.assertEqual(tuple(col["name"] for col in ordered[:len(schema.WORK_COLUMNS)]), schema.WORK_COLUMNS)
                self.assertEqual({col["key"]: col for col in ordered}, before)
                count = len(base.writes())
                schema.arrange_work_columns(base.client)
                self.assertEqual(len(base.writes()), count)


if __name__ == "__main__":
    unittest.main()
