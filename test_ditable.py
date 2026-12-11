import io
import json
import unittest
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


if __name__ == "__main__":
    unittest.main()
