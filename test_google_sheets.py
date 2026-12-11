import json
import unittest
from unittest import mock
from urllib.error import HTTPError

import google_sheets as sheets


class GoogleSheetsTest(unittest.TestCase):
    def test_write_sets_text_values_on_the_configured_tab(self):
        response = mock.MagicMock()
        with (
            mock.patch.object(sheets, "SPREADSHEET_ID", "test-sheet"),
            mock.patch.object(sheets, "TAB_ID", "7"),
            mock.patch.object(sheets.GoogleSheets, "access", return_value="test-access"),
            mock.patch.object(sheets.urllib.request, "urlopen", return_value=response) as urlopen,
        ):
            sheets.GoogleSheets().write([["ФИО", "MAX ID", "Результат сверки"], ["Иванов Иван", "9007199254740993", "Совпало по ФИО"]])

        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "https://sheets.googleapis.com/v4/spreadsheets/test-sheet:batchUpdate")
        self.assertEqual(request.get_header("Authorization"), "Bearer test-access")
        update = json.loads(request.data)["requests"][0]["updateCells"]
        self.assertEqual(update["range"], {"sheetId": 7, "startRowIndex": 0, "startColumnIndex": 0, "endColumnIndex": 3})
        self.assertEqual(update["rows"][1]["values"][1], {"userEnteredValue": {"stringValue": "9007199254740993"}})

    def test_sync_retries_and_excludes_rows_without_ids(self):
        header = ["ФИО", "MAX ID", "Результат сверки"]
        registered = ["Иванов Иван", "42", "Совпало по ФИО"]
        pending = ["Петров Пётр", "", "ID не получен"]
        failures = [HTTPError("https://sheets.googleapis.com", 503, "unavailable", None, None), None]
        with (
            mock.patch.object(sheets.employee_registry, "comparison_rows", return_value=[header, registered, pending]),
            mock.patch.object(sheets.GoogleSheets, "write", side_effect=failures) as write,
            mock.patch.object(sheets.time, "sleep", side_effect=[None, None, KeyboardInterrupt]),
            mock.patch.object(sheets.sys, "stderr"),
        ):
            with self.assertRaises(KeyboardInterrupt):
                sheets.sync_forever()

        self.assertEqual(write.call_args_list, [mock.call([header, registered]), mock.call([header, registered])])


if __name__ == "__main__":
    unittest.main()
