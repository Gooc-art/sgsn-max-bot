import io
import json
import unittest
import urllib.parse
from unittest import mock

import ditable


class DitableTest(unittest.TestCase):
    def test_api_token_is_exchanged_on_the_configured_host(self):
        response = {
            "dtable_uuid": "4307d749-007b-47a6-b731-8323303570ff",
            "access_token": "temporary-token",
            "use_api_gateway": True,
        }
        with (
            mock.patch.dict(ditable.os.environ, {"SGSN_DITABLE_API_TOKEN": "api-token"}),
            mock.patch.object(ditable.urllib.request, "urlopen", return_value=io.BytesIO(json.dumps(response).encode())) as open_url,
        ):
            client = ditable.Ditable()
            client.authenticate()
        request = open_url.call_args.args[0]
        self.assertEqual(request.full_url, "https://ditable.yanao.ru/api/v2.1/dtable/app-access-token/")
        self.assertEqual(request.get_header("Authorization"), "Token api-token")
        self.assertTrue(client.gateway)
        self.assertEqual(client.base_path, f"/api-gateway/api/v2/dtables/{response['dtable_uuid']}")

    def test_sync_updates_changed_records_and_appends_only_new_ids(self):
        client = ditable.Ditable()
        table = {"columns": [{"name": name, "key": str(index)} for index, name in enumerate(ditable.FIELDS)]}
        remote = [
            {"_id": "untouched", "0": "Первый Сотрудник", "1": "42", "2": "Совпало по ФИО"},
            {"_id": "updated", "0": "Второй Сотрудник", "1": "43", "2": "Список не загружен"},
        ]
        rows = [
            ["Первый Сотрудник", "42", "Совпало по ФИО"],
            ["Изменённое Имя", "43", "ФИО нет в списке"],
            ["Третий Сотрудник", "9007199254740993", "Совпало по ФИО"],
        ]
        with (
            mock.patch.object(client, "ensure_table", return_value=table),
            mock.patch.object(client, "list_rows", return_value=remote),
            mock.patch.object(client, "base_request") as request,
        ):
            client.sync(rows)
        self.assertEqual(request.call_args_list, [
            mock.call("PUT", "/batch-update-rows/", {
                "table_name": ditable.TABLE_NAME,
                "updates": [{"row_id": "updated", "row": dict(zip(ditable.FIELDS, rows[1]))}],
            }),
            mock.call("POST", "/batch-append-rows/", {
                "table_name": ditable.TABLE_NAME,
                "rows": [dict(zip(ditable.FIELDS, rows[2]))],
            }),
        ])


class LinkedRowTest(unittest.TestCase):
    def setUp(self):
        self.client = ditable.Ditable("fake")
        self.client.gateway = True
        self.request = mock.Mock()
        self.client.base_request = self.request
        self.link = {"name": "Исполнитель", "key": "0001", "type": "link", "data": {
            "table_id": "0002", "other_table_id": "0001", "link_id": "1002",
        }}
        self.metadata = {"metadata": {"tables": [
            {"name": "Сотрудники", "_id": "0001"},
            {"name": "Поручения", "_id": "0002", "columns": [
                {"name": "Поручение", "key": "0000", "type": "text"},
                self.link,
                {"name": "Срок исполнения", "key": "0003", "type": "date"},
                {"name": "Ожидаемый результат", "key": "0004", "type": "long-text"},
                {"name": "Состояние", "key": "0005", "type": "single-select"},
            ]},
            {"name": "Отчёты", "_id": "0003", "columns": [
                {"name": "Название", "key": "0000", "type": "text"},
                {"name": "Поручение", "key": "0001", "type": "link", "data": {
                    "table_id": "0003", "other_table_id": "0002", "link_id": "1003",
                }},
                {"name": "Вид", "key": "0002", "type": "single-select", "data": {
                    "options": [{"id": "100001", "name": "Промежуточный"}],
                }},
                {"name": "Файлы", "key": "0007", "type": "file"},
                {"name": "Ссылка РСЭД", "key": "0006", "type": "url"},
            ]},
        ]}}
        self.values = {
            "Поручение": "Проверить", "Состояние": "В работе",
            "Срок исполнения": "2026-09-10", "Ожидаемый результат": "Заключение",
        }
        self.appended = {
            "inserted_row_count": 1, "first_row": {"_id": "new-1"}, "row_ids": [{"_id": "new-1"}],
        }
        self.linked = {"_id": "new-1", "Исполнитель": [{"row_id": "staff_1", "display_value": "ФИО"}]}
        self.before_link = [self.metadata, {"_id": "staff_1"}, self.appended]

    def create(self):
        return self.client.append_linked_row("Поручения", self.values, "Исполнитель", "Сотрудники", "staff_1")

    def test_gateway_verifies_link_before_publishing_and_reads_back_task(self):
        self.request.side_effect = [
            *self.before_link, {"success": True}, self.linked, {"success": True},
            {**self.linked, **self.values, "Ожидаемый результат": {"text": "Заключение"},
             "Срок исполнения": "2026-09-10T00:00:00+00:00"},
        ]
        self.assertEqual(self.create(), "new-1")
        read_task = f"/rows/new-1/?table_name={urllib.parse.quote('Поручения')}&convert_keys=true"
        self.assertEqual(self.request.call_args_list, [
            mock.call("GET", "/metadata/"),
            mock.call("GET", f"/rows/staff_1/?table_name={urllib.parse.quote('Сотрудники')}&convert_keys=true"),
            mock.call("POST", "/rows/", {
                "table_name": "Поручения", "apply_default": False, "rows": [{"Поручение": ""}],
            }),
            mock.call("POST", "/links/", {
                "link_id": "1002", "table_id": "0002", "other_table_id": "0001",
                "other_rows_ids_map": {"new-1": ["staff_1"]},
            }),
            mock.call("GET", read_task),
            mock.call("PUT", "/rows/", {"table_name": "Поручения", "updates": [
                {"row_id": "new-1", "row": self.values},
            ]}),
            mock.call("GET", read_task),
        ])

    def test_legacy_adds_a_report_using_only_its_returned_id(self):
        self.client.gateway = False
        values = {"Название": "Первый отчёт", "Вид": "Промежуточный"}
        linked = {"_id": "report", "0001": ["task"]}
        self.request.side_effect = [
            self.metadata, {"_id": "task"}, {"_id": "report"}, {"success": True},
            linked, {"success": True}, {**linked, "0000": "Первый отчёт", "0002": "100001"},
        ]
        result = self.client.append_linked_row("Отчёты", values, "Поручение", "Поручения", "task")
        self.assertEqual(result, "report")
        self.assertEqual(self.request.call_args_list[2:6], [
            mock.call("POST", "/rows/", {
                "table_name": "Отчёты", "apply_default": False, "row": {"Название": ""},
            }),
            mock.call("POST", "/links/", {
                "link_id": "1003", "table_name": "Отчёты", "other_table_name": "Поручения",
                "table_row_id": "report", "other_table_row_id": "task",
            }),
            mock.call("GET", f"/rows/report/?table_name={urllib.parse.quote('Отчёты')}&convert=true"),
            mock.call("PUT", "/batch-update-rows/", {
                "table_name": "Отчёты", "updates": [{"row_id": "report", "row": values}],
            }),
        ])

    def test_rejects_wrong_table_and_unexpected_link_fields_before_append(self):
        self.request.return_value = self.metadata
        self.values["Исполнитель"] = ["other"]
        with self.assertRaises(ValueError):
            self.create()
        del self.values["Исполнитель"]
        self.link["data"]["other_table_id"] = "0003"
        with self.assertRaises(ValueError):
            self.create()
        self.assertEqual(self.request.call_args_list, [mock.call("GET", "/metadata/")] * 2)

    def test_target_must_exist_before_creating_a_draft(self):
        self.request.side_effect = [self.metadata, {"_id": "other"}]
        with self.assertRaises(RuntimeError):
            self.create()
        self.assertEqual(self.request.call_count, 2)

    def test_never_guesses_an_id_or_retries_an_ambiguous_append(self):
        for result in (
            {"inserted_row_count": 1}, {"_id": "../other"}, {"first_row": {"_id": ""}},
            {**self.appended, "inserted_row_count": 2}, {**self.appended, "row_ids": [{"_id": "other"}]},
            {"row_ids": [{"_id": "first"}, {"_id": "second"}]}, TimeoutError(),
        ):
            with self.subTest(result=result):
                self.request.reset_mock()
                self.request.side_effect = [self.metadata, {"_id": "staff_1"}, result]
                with self.assertRaises((RuntimeError, TimeoutError)):
                    self.create()
                self.assertEqual(self.request.call_count, 3)
                self.assertEqual(self.request.call_args.args[2]["rows"], [{"Поручение": ""}])

    def test_missing_wrong_or_multiple_links_never_publish_the_task(self):
        for links in ([], ["other"], ["staff_1", "other"], [{"display_value": "staff_1"}]):
            with self.subTest(links=links):
                self.request.reset_mock()
                self.request.side_effect = [
                    *self.before_link, {"success": True}, {"_id": "new-1", "Исполнитель": links},
                    {"deleted_rows": 1},
                ]
                with self.assertRaisesRegex(RuntimeError, "requested link"):
                    self.create()
                self.assertNotIn("PUT", [call.args[0] for call in self.request.call_args_list])
                self.request.assert_called_with("DELETE", "/rows/", {"table_name": "Поручения", "row_ids": ["new-1"]})

    def test_legacy_link_error_rolls_back_only_the_new_row(self):
        self.client.gateway = False
        self.request.side_effect = [
            self.metadata, {"_id": "staff_1"}, {"_id": "new-1"}, TimeoutError(), {"success": True},
        ]
        with self.assertRaises(TimeoutError):
            self.create()
        self.request.assert_called_with("DELETE", "/rows/", {"table_name": "Поручения", "row_id": "new-1"})

    def test_attachment_readback_allows_server_metadata_but_checks_the_file_and_document_url(self):
        attachment = {"name": "Акт.pdf", "url": "https://example.org/1.pdf", "type": "file", "size": 753}
        values = {"Название": "Отчёт", "Файлы": [attachment], "Ссылка РСЭД": "https://example.org/doc/42"}
        linked = {"_id": "new-1", "Поручение": ["task"]}
        for confirmed, changed in (
            (True, {"Файлы": [{**attachment, "uid": "123", "upload_time": "2026-09-10"}]}),
            (False, {"Файлы": [{**attachment, "url": "https://example.org/2.pdf"}]}),
            (False, {"Ссылка РСЭД": ""}),
        ):
            with self.subTest(changed=changed):
                self.request.reset_mock()
                self.request.side_effect = [
                    self.metadata, {"_id": "task"}, self.appended, {"success": True}, linked,
                    {"success": True}, {**linked, **values, **changed},
                ]
                args = "Отчёты", values, "Поручение", "Поручения", "task"
                if confirmed:
                    self.assertEqual(self.client.append_linked_row(*args), "new-1")
                else:
                    with self.assertRaises(ditable.LinkedRowUncertain):
                        self.client.append_linked_row(*args)
                self.assertEqual(self.request.call_count, 7)

    def test_uncertain_cleanup_reports_the_new_id(self):
        for error in (TimeoutError(), {"deleted_rows": 0}, {"success": True, "deleted_rows": 0}):
            with self.subTest(error=error):
                self.request.side_effect = [
                    *self.before_link, TimeoutError(), error,
                ]
                with self.assertRaises(ditable.LinkedRowUncertain) as caught:
                    self.create()
                self.assertEqual(caught.exception.row_id, "new-1")

    def test_timeout_during_publication_does_not_delete_a_possibly_saved_row(self):
        self.request.side_effect = [*self.before_link, {"success": True}, self.linked, TimeoutError()]
        with self.assertRaises(ditable.LinkedRowUncertain):
            self.create()
        self.assertEqual(self.request.call_args.args[0], "PUT")

    def test_unconfirmed_readback_never_deletes_an_accepted_update(self):
        for result in (
            TimeoutError(), {**self.linked, **self.values, "Исполнитель": []},
            {**self.linked, **self.values, "Состояние": None},
        ):
            with self.subTest(result=result):
                self.request.reset_mock()
                self.request.side_effect = [
                    *self.before_link, {"success": True}, self.linked, {"success": True}, result,
                ]
                with self.assertRaises(ditable.LinkedRowUncertain) as caught:
                    self.create()
                self.assertEqual(caught.exception.row_id, "new-1")
                self.assertEqual(self.request.call_count, 7)


if __name__ == "__main__":
    unittest.main()
