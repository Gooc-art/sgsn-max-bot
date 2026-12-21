import io
import json
import unittest
import urllib.parse
import zipfile
from unittest import mock

import assignment_files as files
import ditable


BASE = "4307d749-007b-47a6-b731-8323303570ff"
SOURCE = "https://files.max.ru/report?key=private-source"
PDF = b"%PDF-1.7\n...\n%%EOF"
ATTACHMENT = {"type": "file", "filename": "Отчёт №1.pdf", "size": len(PDF), "payload": {"url": SOURCE}}
TARGET = {
    "upload_link": ditable.ORIGIN + "/seafhttp/upload-api/private-upload",
    "parent_path": "/asset/" + BASE,
    "workspace_id": 42,
    "file_relative_path": "files/2026-04",
}


class Reply(io.BytesIO):
    """Keep urllib's real authorization and redirect handlers in the tests."""

    def __init__(self, value=b"", redirect=None):
        super().__init__(value if isinstance(value, bytes) else json.dumps(value).encode())
        self.code, self.msg = (302, "Found") if redirect else (200, "OK")
        self.headers = {"location": redirect} if redirect else {}

    def info(self):
        return self.headers


class AssignmentFilesTest(unittest.TestCase):
    def setUp(self):
        self.client = ditable.Ditable("api-token")
        self.client.base_uuid = BASE
        http = mock.patch("urllib.request.AbstractHTTPHandler.do_open")
        proxies = mock.patch("urllib.request.getproxies", return_value={})
        self.http = http.start()
        self.addCleanup(http.stop)
        proxies.start()
        self.addCleanup(proxies.stop)

    def test_validate_rejects_bad_names_sizes_and_sources_before_network(self):
        self.assertEqual(files.validate(ATTACHMENT), ATTACHMENT["filename"])
        cases = [
            {"filename": name} for name in (
                "../a.pdf", "dir\\a.pdf", "a\r\nheader.pdf", 'a".pdf', "a\u202edoc.pdf",
                "report.exe", "report.docm", "report.pdf.cmd", ".pdf", "ж" * 130 + ".pdf", None,
            )
        ]
        cases.extend({"payload": {"url": url}} for url in (
            "http://max.ru/a", "https://max.ru.invalid/a", "https://user@max.ru/a",
            "https://max.ru:8080/a", "https://max.ru:bad/a", None,
        ))
        cases.extend([{"size": files.MAX_BYTES + 1}, {"size": -1}, {"size": True}, {"type": "image"}])
        for case in cases:
            with self.subTest(case=case), self.assertRaises(files.FileError):
                files.upload(self.client, {**ATTACHMENT, **case}, "max-token")
        self.http.assert_not_called()

    def test_private_transfer_uses_server_assigned_name_without_replacing_files(self):
        name = "Отчёт №1(1).pdf"
        self.http.side_effect = [Reply(PDF), Reply(TARGET), Reply([{"name": name, "size": len(PDF)}])]
        result = files.upload(self.client, ATTACHMENT, "max-token")
        source, link, upload = (call.args[1] for call in self.http.call_args_list)
        self.assertEqual(source.full_url, SOURCE)
        self.assertEqual(source.get_header("Authorization"), "max-token")
        self.assertEqual(link.full_url, ditable.ORIGIN + "/api/v2.1/dtable/app-upload-link/")
        self.assertEqual(link.get_header("Authorization"), "Token api-token")
        self.assertEqual(upload.get_method(), "POST")
        self.assertEqual(upload.full_url, TARGET["upload_link"] + "?ret-json=1")
        self.assertFalse(upload.has_header("Authorization"))
        self.assertIn(b'name="parent_dir"\r\n\r\n/asset/' + BASE.encode(), upload.data)
        self.assertIn(b'name="relative_path"\r\n\r\nfiles/2026-04', upload.data)
        self.assertIn(b'name="replace"\r\n\r\n0', upload.data)
        self.assertIn('name="file"; filename="Отчёт №1.pdf"'.encode(), upload.data)
        self.assertIn(PDF, upload.data)
        self.assertNotIn(b"private-source", upload.data)
        self.assertEqual(result, {
            "type": "file", "name": name, "size": len(PDF),
            "url": f"{ditable.ORIGIN}/workspace/42/asset/{BASE}/files/2026-04/{urllib.parse.quote(name)}",
        })

    def test_cdn_never_receives_token_and_workspace_fallback_is_private(self):
        target = TARGET.copy()
        del target["workspace_id"]
        self.http.side_effect = [
            Reply(redirect="https://cdn.okcdn.ru/file"), Reply(PDF), Reply(target),
            Reply({"workspace_id": 42, "dtable_uuid": BASE}),
            Reply([{"name": "a.pdf", "size": len(PDF)}]),
        ]
        file = {**ATTACHMENT, "payload": {"url": "https://fu.oneme.ru/document"}}
        result = files.upload(self.client, file, "max-token")
        for call in self.http.call_args_list[:2]:
            self.assertFalse(call.args[1].has_header("Authorization"))
        self.assertIn("/workspace/42/", result["url"])

    def test_allowed_max_redirect_drops_authorization_header(self):
        self.http.side_effect = [Reply(redirect="https://cdn.okcdn.ru/file"), Reply(PDF[:-1])]
        with self.assertRaises(files.FileError):
            files.upload(self.client, ATTACHMENT, "max-token")
        original, redirected = (call.args[1] for call in self.http.call_args_list)
        self.assertEqual(original.get_header("Authorization"), "max-token")
        self.assertFalse(redirected.has_header("Authorization"))

    def test_invalid_redirects_and_errors_do_not_disclose_signed_urls(self):
        for responses in (
            [Reply(redirect="https://example.org/private-source")],
            [Reply(PDF), Reply(redirect=ditable.ORIGIN + "/private-upload")],
            [Reply(PDF), Reply(TARGET), Reply(redirect="https://example.org/private-upload")],
            [OSError(SOURCE)], [Reply(PDF), OSError("api-token")],
        ):
            self.http.reset_mock()
            self.http.side_effect = responses
            with self.assertRaises(files.FileError) as error:
                files.upload(self.client, ATTACHMENT, "max-token")
            self.assertEqual(self.http.call_count, len(responses))
            self.assertNotRegex(str(error.exception), "private-|https|token")

    def test_untrusted_or_cross_base_target_never_receives_a_file(self):
        for invalid in (
            {"upload_link": "https://ditable.yanao.ru.invalid/seafhttp/upload-api/private-upload"},
            {"upload_link": "http://ditable.yanao.ru/seafhttp/upload-api/private-upload"},
            {"upload_link": ditable.ORIGIN + "/api/v2.1/other-endpoint"},
            {"workspace_id": "../../"}, {"file_relative_path": "../files/2026-04"},
            {"parent_path": "/asset/00000000-0000-0000-0000-000000000001"},
        ):
            self.http.reset_mock()
            self.http.side_effect = [Reply(PDF), Reply({**TARGET, **invalid})]
            with self.subTest(invalid=invalid), self.assertRaises(files.FileError):
                files.upload(self.client, ATTACHMENT, "max-token")
            self.assertEqual(self.http.call_count, 2)

    def test_download_size_and_document_content_checked_before_upload(self):
        for data in (b"", b"MZ disguised executable", PDF + b"x"):
            self.http.reset_mock()
            self.http.side_effect = [Reply(data)]
            with mock.patch.object(files, "MAX_BYTES", len(PDF)), self.assertRaises(files.FileError):
                files.upload(self.client, ATTACHMENT, "max-token")
            self.assertEqual(self.http.call_count, 1)

    def test_office_archive_type_and_macro_checks(self):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            archive.writestr("[Content_Types].xml", b"")
            archive.writestr("word/document.xml", b"")
        self.assertTrue(files._matches("docx", data.getvalue()))
        self.assertFalse(files._matches("xlsx", data.getvalue()))
        with zipfile.ZipFile(data, "a") as archive:
            archive.writestr("word/vbaProject.bin", b"")
        self.assertFalse(files._matches("docx", data.getvalue()))

    def test_opendocument_uses_uncompressed_mime_marker(self):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            archive.writestr("mimetype", b"application/vnd.oasis.opendocument.text")
            archive.writestr("content.xml", b"")
        self.assertTrue(files._matches("odt", data.getvalue()))
        self.assertFalse(files._matches("ods", data.getvalue()))

    def test_bad_upload_response_is_never_used_as_file_metadata(self):
        for stored in ([{"name": "../x.pdf", "size": len(PDF)}], [{"name": "a.pdf", "size": 0}], []):
            self.http.side_effect = [Reply(PDF), Reply(TARGET), Reply(stored)]
            with self.assertRaises(files.FileError):
                files.upload(self.client, ATTACHMENT, "max-token")


if __name__ == "__main__":
    unittest.main()
