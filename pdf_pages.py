from __future__ import annotations

import os
import re
import subprocess
import time
import urllib.parse
import urllib.request
from pathlib import Path


MAX_BYTES = 64 * 1024 * 1024
MAX_PAGES = 100
MAX_MERGE_FILES = 10
MERGE_DOWNLOAD_TIMEOUT_SECONDS = 90
MEDIA_DOMAINS = ("max.ru", "oneme.ru", "okcdn.ru")
DOWNLOAD_TIMEOUT_SECONDS = 45
PROCESS_TIMEOUT_SECONDS = 60


class PdfError(ValueError):
    pass


def parse_selection(text: str) -> list[int]:
    if not text.strip() or len(text) > 600:
        raise PdfError("Укажите номера страниц через запятую, например 3–5, 12.")
    pages = {}
    for part in text.strip().split(","):
        match = re.fullmatch(r"\s*([0-9]{1,6})(?:\s*[-–—]\s*([0-9]{1,6}))?\s*", part)
        if not match:
            raise PdfError("Укажите номера страниц через запятую, например 3–5, 12.")
        start = int(match[1])
        end = int(match[2]) if match[2] else start
        if start < 1 or end < start:
            raise PdfError("Проверьте диапазон. Нумерация страниц начинается с 1.")
        if end - start >= MAX_PAGES:
            raise PdfError(f"За один раз можно выбрать до {MAX_PAGES} страниц.")
        pages.update(dict.fromkeys(range(start, end + 1)))
        if len(pages) > MAX_PAGES:
            raise PdfError(f"За один раз можно выбрать до {MAX_PAGES} страниц.")
    return list(pages)


def media_host(url: str) -> str:
    parsed = urllib.parse.urlsplit(url)
    host = parsed.hostname or ""
    if (
        parsed.scheme != "https"
        or parsed.username is not None
        or parsed.port not in {None, 443}
        or not any(host == domain or host.endswith("." + domain) for domain in MEDIA_DOMAINS)
    ):
        raise PdfError("Пришлите PDF файлом в MAX, чтобы бот мог его открыть.")
    return host


class MediaRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        media_host(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download(url: str, destination: Path, token: str, *, max_bytes: int = MAX_BYTES, deadline: float | None = None) -> None:
    host = media_host(url)
    request = urllib.request.Request(url)
    if host == "max.ru" or host.endswith(".max.ru"):
        request.add_unredirected_header("Authorization", token)
    opener = urllib.request.build_opener(MediaRedirect())
    now = time.monotonic()
    deadline = min(deadline, now + DOWNLOAD_TIMEOUT_SECONDS) if deadline is not None else now + DOWNLOAD_TIMEOUT_SECONDS
    if deadline <= now:
        raise PdfError("PDF не успели загрузиться. Попробуйте отправить меньше файлов.")
    with opener.open(request, timeout=min(15, deadline - now)) as response, destination.open("wb") as file:
        size = 0
        while chunk := response.read(256 * 1024):
            size += len(chunk)
            if size > max_bytes:
                raise PdfError("Общий размер PDF больше 64 МБ.")
            if time.monotonic() > deadline:
                raise PdfError("PDF не успел загрузиться. Пришлите его ещё раз.")
            file.write(chunk)
    with destination.open("rb") as file:
        if b"%PDF-" not in file.read(1024):
            raise PdfError("Файл не распознан как PDF. Пришлите PDF-документ.")


def run_pdf(deadline: float, *command: str) -> str:
    remaining = max(0.1, deadline - time.monotonic())
    try:
        return subprocess.run(
            command, capture_output=True, text=True, errors="replace", timeout=remaining, check=True,
            env={"PATH": os.defpath, "LC_ALL": "C"},
        ).stdout
    except subprocess.CalledProcessError:
        raise PdfError("Не удалось обработать PDF. Проверьте, что файлы открываются без пароля.") from None
    except subprocess.TimeoutExpired:
        raise PdfError("PDF слишком долго обрабатывается. Попробуйте выбрать меньше страниц или файлов.") from None


def merge_files(sources: list[Path], destination: Path, deadline: float | None = None) -> None:
    if deadline is None:
        deadline = time.monotonic() + PROCESS_TIMEOUT_SECONDS
    run_pdf(deadline, "pdfunite", *(str(path) for path in sources), str(destination))
    if destination.stat().st_size > MAX_BYTES:
        raise PdfError("Готовый PDF больше 64 МБ. Попробуйте выбрать меньше страниц или файлов.")


def page_count(source: Path, deadline: float) -> int:
    info = run_pdf(deadline, "pdfinfo", str(source))
    count = re.search(r"^Pages:\s+(\d+)\s*$", info, re.MULTILINE)
    if not count:
        raise PdfError("Не удалось определить количество страниц PDF.")
    return int(count[1])


def compress_file(source: Path, destination: Path) -> bool:
    deadline = time.monotonic() + PROCESS_TIMEOUT_SECONDS
    pages = page_count(source, deadline)
    run_pdf(
        deadline, "gs", "-q", "-dSAFER", "-dBATCH", "-dNOPAUSE", "-dPDFSTOPONERROR",
        "-sDEVICE=pdfwrite", "-dPDFSETTINGS=/ebook", "-dAutoRotatePages=/None",
        f"-sOutputFile={destination}", "-f", str(source),
    )
    if page_count(destination, deadline) != pages:
        raise PdfError("Не удалось сжать PDF с сохранением всех страниц.")
    return destination.stat().st_size < source.stat().st_size


def extract_pages(source: Path, destination: Path, pages: list[int]) -> None:
    deadline = time.monotonic() + PROCESS_TIMEOUT_SECONDS
    count = page_count(source, deadline)
    if max(pages) > count:
        raise PdfError(f"В PDF всего {count} стр. Укажите номера в этом диапазоне.")

    files = []
    total = 0
    for page in pages:
        path = destination.parent / f"sheet-{page}.pdf"
        run_pdf(deadline, "pdfseparate", "-f", str(page), "-l", str(page), str(source), str(destination.parent / "sheet-%d.pdf"))
        total += path.stat().st_size
        if total > MAX_BYTES:
            raise PdfError("Выбранные страницы слишком большие для отправки. Выберите меньше страниц.")
        files.append(path)
    if len(files) == 1:
        files[0].replace(destination)
    else:
        merge_files(files, destination, deadline)
