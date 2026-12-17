from __future__ import annotations

import re
import subprocess
import tempfile
import time
import unicodedata
import urllib.parse
import urllib.request
from calendar import monthrange
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from xml.etree import ElementTree

import ditable
import employee_registry


TOKEN_FILE = Path("~/.config/sgsn-max-bot/ditable-objects.token").expanduser()
OBJECT_TABLE = "Объекты"
ORGANIZATION_TABLE = "Организация"
INSPECTOR_COLUMN = "Ответсвеный инспектор"
PROGRAM_COLUMN = "Программа проведения проверки"
MAX_PROGRAM_BYTES = 64 * 1024 * 1024
OBJECT_HEADERS = ["№", "Объект", "Организация", "Статус строительства", "Программ проверок"]
CHECK_HEADERS = [
    "Объект", "Организация", "Мероприятие", "Дата события по программе", "Плановый срок проверки",
    "Программа", "Ссылка на программу", "Примечание",
]
MONTHS = (
    "Январь", "Февраль", "Март", "Апрель", "Май", "Июнь",
    "Июль", "Август", "Сентябрь", "Октябрь", "Ноябрь", "Декабрь",
)
MONTHS_GENITIVE = (
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
)
ROMAN = ("I", "II", "III", "IV")
PERIOD_LABELS = {"month": "Месяц", "quarter": "Квартал", "half": "Полугодие", "year": "Год"}
MONTH_NUMBER = {
    name.casefold(): index for names in (MONTHS, MONTHS_GENITIVE) for index, name in enumerate(names, 1)
}
MONTH_PATTERN = "|".join(MONTH_NUMBER)
DATE = re.compile(
    rf"\b(?:(?P<day>\d{{1,2}})[./-](?P<month>\d{{1,2}})[./-](?P<year>\d{{4}}|\d{{2}})"
    rf"|(?P<text_day>\d{{1,2}})\s+(?P<text_month>{MONTH_PATTERN})\s+(?P<text_year>\d{{4}}))\b",
    re.I,
)
RELATIVE_TERM = re.compile(
    r"\b(?:в\s+течение|не\s+(?:позднее|ранее)|со\s+дня|с\s+момента)\b|"
    r"\b\d+\s*(?:(?:рабочих|календарных)\s+)?(?:дн\w*|суток|недел\w*|месяц\w*)",
    re.I,
)
CALENDAR_TERM = re.compile(
    rf"\b(?:(?P<number>iv|iii|ii|i|[1-4])(?:-?[йые])?\s+(?P<unit>квартал\w*|полугоди\w*)"
    rf"|(?P<name>{MONTH_PATTERN}))\s+(?P<year>\d{{4}})\b",
    re.I,
)
YEAR_TERM = re.compile(r"\b(\d{4})\s*(?:год(?:а|у|ом)?|г)\.?", re.I)


class RegistryError(ValueError):
    pass


@dataclass(frozen=True)
class Program:
    name: str
    url: str


@dataclass(frozen=True)
class InspectorObject:
    name: str
    organization: str
    status: str
    programs: tuple[Program, ...]


@dataclass(frozen=True)
class Period:
    start: date
    end: date
    label: str


@dataclass(frozen=True)
class Word:
    left: float
    top: float
    right: float
    text: str


@dataclass(frozen=True)
class ScheduleColumns:
    first_page: int
    header_top: float
    index_left: float
    event_left: float
    term_left: float
    term_right: float


@dataclass(frozen=True)
class Check:
    stage: str
    event_date: str
    term: str


def periods(kind: str, year: int) -> list[Period]:
    if kind == "month":
        labels = MONTHS
    elif kind in {"quarter", "half"}:
        labels = tuple(f"{number} {PERIOD_LABELS[kind].lower()}" for number in ROMAN[:4 if kind == "quarter" else 2])
    else:
        return [Period(date(year, 1, 1), date(year, 12, 31), f"{year} год")]
    size = 12 // len(labels)
    return [
        Period(date(year, month - size + 1, 1), date(year, month, monthrange(year, month)[1]), f"{label} {year}")
        for month, label in zip(range(size, 13, size), labels)
    ]


def dated_window(text: str) -> Period | None:
    matches = list(DATE.finditer(text))
    dates = []
    for match in matches:
        year = int(match["year"] or match["text_year"])
        if match["year"] and len(match["year"]) == 2:
            year += 2000
        month = int(match["month"]) if match["month"] else MONTH_NUMBER[match["text_month"].casefold()]
        try:
            dates.append(date(year, month, int(match["day"] or match["text_day"])))
        except ValueError:
            return None
    if len(dates) == 1:
        return Period(dates[0], dates[0], "")
    if len(dates) == 2 and dates[0] <= dates[1]:
        separator = text[matches[0].end():matches[1].start()]
        if re.fullmatch(r"\s*(?:г\.?\s*)?(?:[–—-]|по|до)\s*", separator, re.I):
            return Period(dates[0], dates[1], "")
    return None


def calendar_window(text: str) -> Period | None:
    normalized = unicodedata.normalize("NFKC", text)
    if match := CALENDAR_TERM.search(normalized):
        year = int(match["year"])
        if not year:
            return None
        if match["name"]:
            return periods("month", year)[MONTH_NUMBER[match["name"].casefold()] - 1]
        number = match["number"].upper()
        index = int(number) - 1 if number.isdigit() else ROMAN.index(number)
        options = periods("quarter" if match["unit"].casefold().startswith("квартал") else "half", year)
        return options[index] if index < len(options) else None
    if match := YEAR_TERM.fullmatch(normalized.strip()):
        if year := int(match[1]):
            return periods("year", year)[0]
    return None


def checks_in_period(rows: list[list[str]], period: Period) -> tuple[list[list[str]], int]:
    included = [rows[0]]
    undated = 0
    for row in rows[1:]:
        event, term = row[3:5]
        has_date = DATE.search(term) is not None
        window = dated_window(term) if has_date else calendar_window(term)
        note = ""
        if window is None and not has_date and RELATIVE_TERM.search(term):
            window = dated_window(event) or calendar_window(event)
            note = "Отобрано по дате события. Срок проверки зависит от события."
        if window is None:
            undated += 1
        elif window.start <= period.end and period.start <= window.end:
            if has_date and window.start < window.end:
                # Normalize a bare date range while retaining any conditions in the original term.
                first, last = DATE.finditer(term)
                prefix = term[:first.start()].strip().casefold()
                suffix = term[last.end():].strip().casefold()
                if prefix in {"", "с"} and suffix in {"", "г.", "года"}:
                    term = f"с {window.start:%d.%m.%Y} по {window.end:%d.%m.%Y}"
            included.append([*row[:4], term, *row[5:-1], " ".join(filter(None, (row[-1], note)))])
    return included, undated


def object_rows(objects: list[InspectorObject]) -> list[list[str]]:
    return [
        OBJECT_HEADERS,
        *[[str(index), obj.name, obj.organization, obj.status, str(len(obj.programs))]
          for index, obj in enumerate(objects, 1)],
    ]


def confirmed_name(user_id: str) -> str | None:
    if not employee_registry.DATABASE.is_file():
        return None
    return next((
        name for name, saved_id, status in employee_registry.registered_rows()[1:]
        if saved_id == user_id and status == "Совпало по ФИО"
    ), None)


def name_key(name: str) -> str:
    return employee_registry.name_key(" ".join(unicodedata.normalize("NFC", name).split()))


def connect() -> ditable.Ditable:
    try:
        token = TOKEN_FILE.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError) as exc:
        raise RegistryError("Реестр объектов пока недоступен. Обратитесь к администратору.") from exc
    if not token:
        raise RegistryError("Реестр объектов пока недоступен. Обратитесь к администратору.")
    return ditable.Ditable(token)


def same_origin(url: str) -> bool:
    try:
        parsed = urllib.parse.urlsplit(url)
        return (
            parsed.scheme == "https" and parsed.hostname == urllib.parse.urlsplit(ditable.ORIGIN).hostname
            and parsed.username is None and parsed.port in {443, None}
        )
    except ValueError:
        return False


def programs_in(row: dict) -> tuple[Program, ...]:
    raw = row.get(PROGRAM_COLUMN)
    if not isinstance(raw, list):
        return ()
    result = []
    for file in raw:
        if not isinstance(file, dict) or not isinstance(file.get("url"), str) or not file["url"]:
            continue
        url = urllib.parse.urljoin(ditable.ORIGIN, file["url"])
        if not same_origin(url):
            continue
        parsed = urllib.parse.urlsplit(url)
        name = file.get("name") or urllib.parse.unquote(Path(parsed.path).name)
        result.append(Program(str(name), parsed._replace(query="", fragment="").geturl()))
    return tuple(result)


def load_objects(client: ditable.Ditable, inspector_name: str) -> list[InspectorObject]:
    key = name_key(inspector_name)
    rows = client.list_rows(OBJECT_TABLE)
    if rows and not any(INSPECTOR_COLUMN in row or "Ответственный инспектор" in row for row in rows):
        raise RegistryError("В реестре не найден столбец ответственного инспектора.")
    assigned = [row for row in rows if name_key(str(row.get(INSPECTOR_COLUMN) or row.get("Ответственный инспектор") or "")) == key]
    if not assigned:
        return []
    organizations = {row["_id"]: str(row.get("Название") or "").strip() for row in client.list_rows(ORGANIZATION_TABLE)}
    objects = []
    for row in assigned:
        names = []
        for link in row.get("Организация") or []:
            if isinstance(link, dict):
                name = organizations.get(link.get("row_id")) or link.get("display_value")
                if name:
                    names.append(str(name))
        objects.append(InspectorObject(
            str(row.get("Название объекта") or "Объект без названия").strip(),
            ", ".join(dict.fromkeys(names)),
            str(row.get("Статус строительства") or "").strip(),
            programs_in(row),
        ))
    return sorted(objects, key=lambda row: row.name.casefold())


class AttachmentRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, new_url):
        if not same_origin(new_url):
            raise RegistryError("Ссылка на вложение ведёт за пределы ДиТейбла.")
        return super().redirect_request(req, fp, code, msg, headers, new_url)


def download_program(client: ditable.Ditable, program: Program, destination: Path) -> None:
    marker = f"/{client.base_uuid}/"
    path = urllib.parse.unquote(urllib.parse.urlsplit(program.url).path)
    if not client.base_uuid or marker not in path:
        raise RegistryError("Не удалось определить путь к программе.")
    asset = path.split(marker, 1)[1]
    if ".." in asset.split("/"):
        raise RegistryError("Не удалось определить путь к программе.")
    query = urllib.parse.urlencode({"path": asset})
    response = client.request("GET", f"/api/v2.1/dtable/app-download-link/?{query}", client.api_token)
    url = urllib.parse.urljoin(ditable.ORIGIN, response["download_link"])
    if not same_origin(url):
        raise RegistryError("Ссылка на вложение ведёт за пределы ДиТейбла.")
    opener = urllib.request.build_opener(AttachmentRedirect())
    deadline = time.monotonic() + 45
    with opener.open(url, timeout=15) as incoming, destination.open("wb") as file:
        size = 0
        while chunk := incoming.read(256 * 1024):
            size += len(chunk)
            if time.monotonic() > deadline:
                raise RegistryError("Программа не успела загрузиться.")
            if size > MAX_PROGRAM_BYTES:
                raise RegistryError("Программа больше 64 МБ.")
            file.write(chunk)


def program_layout(client: ditable.Ditable, program: Program) -> bytes:
    with tempfile.TemporaryDirectory(prefix="sgsn-program-") as temp:
        source = Path(temp) / "program.pdf"
        download_program(client, program, source)
        with source.open("rb") as file:
            if b"%PDF-" not in file.read(1024):
                raise RegistryError("Для разбора требуется PDF.")
        result = subprocess.run(
            ["pdftotext", "-bbox-layout", str(source), "-"], capture_output=True, check=True, timeout=15,
        )
    return result.stdout


def schedule_columns(pages: list[tuple[float, list[Word]]]) -> ScheduleColumns | None:
    # The current DiTable programs put the triggering event and the inspection period in adjacent columns.
    for page_index, (_, words) in enumerate(pages):
        for term in words:
            if term.text.casefold() != "срок,":
                continue
            same_line = [word for word in words if abs(word.top - term.top) <= 3]
            event = next((word for word in same_line if word.text.casefold() == "срок" and 27 < term.left - word.left < 82), None)
            documents = next((word for word in same_line if word.text.casefold().startswith("документ") and 25 < word.left - term.left < 85), None)
            number = next((word for word in same_line if word.text in {"№", "N", "N°"} and word.left < event.left / 2), None) if event else None
            if not (event and documents and number):
                continue
            term_left = term.left - 15
            term_right = documents.left - 4
            heading = " ".join(
                word.text.casefold() for word in words
                if term.top <= word.top <= term.top + 85 and term_left <= word.left < term_right
            )
            if "течение" in heading and "контрольное" in heading:
                return ScheduleColumns(page_index, term.top, number.left, event.left - 13, term_left, term_right)
    return None


def cell_text(words: list[Word], left: float, right: float) -> str:
    selected = [word for word in words if left <= word.left < right and word.right <= right + 3]
    text = " ".join(word.text for word in sorted(selected, key=lambda word: (round(word.top, 1), word.left)))
    return " ".join(text.split())


def planned_checks(layout: bytes) -> list[Check]:
    root = ElementTree.fromstring(layout)
    pages = []
    for page in root.findall(".//{*}page"):
        words = [
            Word(float(word.attrib["xMin"]), float(word.attrib["yMin"]), float(word.attrib["xMax"]), word.text or "")
            for word in page.findall(".//{*}word") if word.text
        ]
        pages.append((float(page.attrib["height"]), words))
    columns = schedule_columns(pages)
    if columns is None:
        return []
    starts = []
    for page_index in range(columns.first_page, len(pages)):
        height, words = pages[page_index]
        for word in sorted(words, key=lambda word: word.top):
            if min(40, height / 3) < word.top < height - 33 and abs(word.left - columns.index_left) < 14:
                if page_index == columns.first_page and word.top < columns.header_top + 85:
                    continue
                number = re.fullmatch(r"(\d{1,3})[.)]?", word.text)
                if number and int(number[1]) == len(starts) + 1:
                    starts.append((page_index, word.top - 2))
    checks = []
    for index, (first, top) in enumerate(starts, 1):
        last, bottom = starts[index] if index < len(starts) else (first, pages[first][0] - 33)
        event_lines = []
        term_lines = []
        for page_index in range(first, last + 1):
            height, words = pages[page_index]
            cell_top = top if page_index == first else 40
            cell_bottom = bottom if page_index == last else height - 33
            row = [word for word in words if cell_top <= word.top < cell_bottom]
            event_lines.append(cell_text(row, columns.event_left, columns.term_left))
            term_lines.append(cell_text(row, columns.term_left, columns.term_right))
        event = " ".join(event_lines).strip()
        term = " ".join(term_lines).strip()
        checks.append(Check(
            f"Проверка № {index}",
            event if len(event) <= 160 and (DATE.search(event) or calendar_window(event)) else "",
            term if len(term) <= 320 and (DATE.search(term) or calendar_window(term) or RELATIVE_TERM.search(term)) else "",
        ))
    return checks


def check_rows(client: ditable.Ditable, objects: list[InspectorObject]) -> list[list[str]]:
    programs = dict.fromkeys(program for obj in objects for program in obj.programs)

    def extract(program: Program) -> tuple[list[Check], str]:
        try:
            entries = planned_checks(program_layout(client, program))
            return entries, "" if entries else "Требует проверки. Плановый срок не распознан."
        except (OSError, ValueError, KeyError, ElementTree.ParseError, subprocess.SubprocessError):
            return [], "Требует проверки. Программа не прочитана."

    with ThreadPoolExecutor(max_workers=3) as pool:
        schedules = dict(zip(programs, pool.map(extract, programs)))
    rows = [CHECK_HEADERS]
    for obj in objects:
        if not obj.programs:
            rows.append([obj.name, obj.organization, "", "", "", "", "", "Программа отсутствует в реестре."])
        for program in obj.programs:
            entries, note = schedules[program]
            for check in entries or [Check("", "", "")]:
                row_note = note or ("" if check.term else "Требует проверки. Плановый срок не распознан.")
                rows.append([obj.name, obj.organization, check.stage, check.event_date, check.term, program.name, program.url, row_note])
    return rows
