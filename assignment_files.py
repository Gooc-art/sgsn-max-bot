"""Transfer one MAX attachment to a private DiTable report file column."""

from __future__ import annotations

import io
import json
import re
import time
import urllib.parse
import urllib.request
import uuid
import zipfile

import ditable
import okr_data
import pdf_pages


MAX_BYTES = 10 * 1024 * 1024
OFFICE_XML = {"docx": "word/document.xml", "xlsx": "xl/workbook.xml", "pptx": "ppt/presentation.xml"}
OPEN_DOCUMENT = {"odt": "text", "ods": "spreadsheet", "odp": "presentation"}
LEGACY_OFFICE = {"doc", "xls", "ppt"}
TOO_LARGE = "Файл больше 10 МБ. Пришлите файл меньшего размера."
INVALID_ATTACHMENT = "Не удалось открыть вложение. Пришлите документ файлом в MAX."
UPLOAD_FAILED = "Не удалось сохранить файл в ДиТейбле. Попробуйте ещё раз."


class FileError(ValueError):
    pass


def _extension(name: str) -> str:
    if (not isinstance(name, str) or not re.fullmatch(r"[\w№()\[\] ,.+–—-]+", name)
            or name.startswith((".", " ")) or len(name.encode()) > 255):
        raise FileError("Переименуйте файл. Используйте буквы, цифры, пробелы, дефис или подчёркивание.")
    extension = name.rpartition(".")[2].lower()
    if "." not in name or extension not in {"pdf", *OFFICE_XML, *OPEN_DOCUMENT, *LEGACY_OFFICE}:
        raise FileError("Пришлите PDF, документ Word, Excel, PowerPoint или OpenDocument.")
    return extension


def validate(file: dict) -> str:
    if not isinstance(file, dict) or file.get("type", "file") != "file":
        raise FileError(INVALID_ATTACHMENT)
    name = file.get("filename")
    _extension(name)
    size = file.get("size")
    if size is not None:
        if type(size) is not int or size < 0:
            raise FileError(INVALID_ATTACHMENT)
        if size > MAX_BYTES:
            raise FileError(TOO_LARGE)
    payload = file.get("payload")
    url = payload.get("url") if isinstance(payload, dict) else None
    if not isinstance(url, str) or not url:
        raise FileError(INVALID_ATTACHMENT)
    try:
        pdf_pages.media_host(url)
    except ValueError:
        raise FileError(INVALID_ATTACHMENT) from None
    return name


def download_max_file(url: str, max_token: str) -> bytes:
    host = pdf_pages.media_host(url)
    request = urllib.request.Request(url)
    if host == "max.ru" or host.endswith(".max.ru"):
        request.add_unredirected_header("Authorization", max_token)
    opener = urllib.request.build_opener(pdf_pages.MediaRedirect())
    deadline = time.monotonic() + pdf_pages.DOWNLOAD_TIMEOUT_SECONDS
    data = io.BytesIO()
    with opener.open(request, timeout=15) as response:
        while chunk := response.read(256 * 1024):
            if data.tell() + len(chunk) > MAX_BYTES:
                raise FileError(TOO_LARGE)
            if time.monotonic() > deadline:
                raise FileError("Файл не успел загрузиться. Пришлите его ещё раз.")
            data.write(chunk)
    return data.getvalue()


def _matches(extension: str, data: bytes) -> bool:
    # Check signatures and archive entries without extracting or running documents.
    if extension == "pdf":
        return data.startswith(b"%PDF-")
    if extension in LEGACY_OFFICE:
        return data.startswith(bytes.fromhex("d0cf11e0a1b11ae1"))
    if not data.startswith(b"PK\x03\x04"):
        return False
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = archive.namelist()
        if extension in OFFICE_XML:
            return (OFFICE_XML[extension] in names and "[Content_Types].xml" in names
                    and not any(name.lower().endswith("vbaproject.bin") for name in names))
        mime = ("application/vnd.oasis.opendocument." + OPEN_DOCUMENT[extension]).encode()
        entry = archive.getinfo("mimetype")
        # OpenDocument stores the MIME marker uncompressed. Never inflate user data.
        return ("content.xml" in names and entry.compress_type == zipfile.ZIP_STORED
                and entry.file_size == len(mime) and archive.read(entry) == mime)


def _app_request(opener, token: str, endpoint: str) -> dict:
    request = urllib.request.Request(f"{ditable.ORIGIN}/api/v2.1/dtable/{endpoint}/")
    request.add_unredirected_header("Authorization", f"Token {token}")
    with opener.open(request, timeout=15) as response:
        return json.load(response)


def _send(client: ditable.Ditable, name: str, data: bytes) -> dict:
    opener = urllib.request.build_opener(okr_data.NoRedirect())
    target = _app_request(opener, client.api_token, "app-upload-link")
    parent = target["parent_path"]
    relative = target["file_relative_path"].strip("/")
    upload_url = urllib.parse.urljoin(ditable.ORIGIN, target["upload_link"])
    if (not re.fullmatch(re.escape(ditable.ORIGIN) + r"(?::443)?/seafhttp/upload-api/[a-zA-Z0-9_-]+/?", upload_url)
            or not re.fullmatch(r"files/[0-9]{4}-[0-9]{2}", relative)
            or not re.fullmatch(r"/asset/[0-9a-fA-F-]+", parent)):
        raise FileError(UPLOAD_FAILED)
    base = uuid.UUID(parent.split("/")[-1])
    if client.base_uuid and base != uuid.UUID(client.base_uuid):
        raise FileError(UPLOAD_FAILED)
    workspace = target.get("workspace_id")
    if workspace is None:
        access = _app_request(opener, client.api_token, "app-access-token")
        if uuid.UUID(access["dtable_uuid"]) != base:
            raise FileError(UPLOAD_FAILED)
        workspace = access["workspace_id"]
    if not re.fullmatch(r"[1-9][0-9]*", str(workspace)):
        raise FileError(UPLOAD_FAILED)

    boundary = uuid.uuid4().hex
    fields = {"parent_dir": parent, "relative_path": relative, "replace": "0"}
    parts = [
        f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode()
        for key, value in fields.items()
    ]
    parts.extend([
        (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
         'Content-Type: application/octet-stream\r\n\r\n').encode(),
        data, f"\r\n--{boundary}--\r\n".encode(),
    ])
    # The short-lived upload URL is already authorized. Neither token goes into this POST.
    request = urllib.request.Request(upload_url + "?ret-json=1", data=b"".join(parts),
                                     headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with opener.open(request, timeout=45) as response:
        stored, = json.load(response)
    stored_name = stored["name"]
    if _extension(stored_name) != _extension(name) or stored["size"] != len(data):
        raise FileError(UPLOAD_FAILED)
    url = f"{ditable.ORIGIN}/workspace/{workspace}/asset/{base}/{relative}/{urllib.parse.quote(stored_name)}"
    return {"type": "file", "name": stored_name, "size": len(data), "url": url}


def upload(client: ditable.Ditable, file: dict, max_token: str) -> dict:
    name = validate(file)
    try:
        data = download_max_file(file["payload"]["url"], max_token)
        if file.get("size") and len(data) != file["size"]:
            raise FileError(INVALID_ATTACHMENT)
        if not _matches(_extension(name), data):
            raise FileError("Содержимое файла не соответствует формату документа.")
    except FileError:
        raise
    except Exception:
        raise FileError(INVALID_ATTACHMENT) from None
    try:
        return _send(client, name, data)
    except Exception:
        # Network errors can include the signed link or other credentials.
        raise FileError(UPLOAD_FAILED) from None
