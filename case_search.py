from __future__ import annotations

import csv
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, time
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from sud_export import COURTS, absolutize, clean, parse_schedule, schedule_url


NUMBER = re.compile(r"(?<![\w-])(?:[0-9]{1,3}[а-яё]{0,3}|[а-яё]{1,3})\s*-\s*[0-9]{1,9}\s*/\s*[0-9]{4}(?!\w)")
TRANSLATION = str.maketrans("–—−‑acekmoptxy", "----асекмортху")
LINK = re.compile(r"<a\b[^>]*\bhref\s*=\s*['\"]([^'\"]+)['\"][^>]*>(.*?)</a>", re.I | re.S)
ROWS = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.I | re.S)
CELLS = re.compile(r"<td\b[^>]*>(.*?)</td>", re.I | re.S)
CANCELLED = re.compile(r"отменен|отменён|снят|отложен|перенесен|перенесён|не состоял", re.I)
MOVEMENT = re.compile(r"<div\b[^>]*\bid\s*=\s*['\"]cont2['\"]", re.I)
NO_MATCHES = re.compile(r"\b(?:дел[оа] не найден[оы]|ничего не найдено|не найдено ни одной записи)\b", re.I)
MAX_RESULTS = 6
# Category IDs and number fields used by the courts' public forms.
CATEGORIES = {
    "1": (1540006, "u1_case"),
    "2": (1540005, "g1_case"),
    "2а": (41, "p1_case"),
    "5": (1500001, "adm_case"),
    "11": (5, "g2_case"),
    "12": (1502001, None),
    "13": (1610001, None),
    "22": (4, "u2_case"),
    "33": (5, "g2_case"),
    "33а": (42, "p2_case"),
}


@dataclass(frozen=True)
class Hearing:
    day: date
    at: time | None = None

    def is_upcoming(self, now: datetime) -> bool:
        return self.day > now.date() or self.day == now.date() and (self.at is None or self.at >= now.time())

    def sort_key(self) -> tuple[date, time]:
        return self.day, self.at or time.max

    def label(self) -> str:
        return f"{self.day:%d.%m.%Y}" + (f" в {self.at:%H:%M}" if self.at else "")


@dataclass(frozen=True)
class HearingEvent:
    hearing: Hearing
    cancelled: bool


@dataclass
class Match:
    host: str
    url: str
    hearing: Hearing | None = None
    saved_hearing: Hearing | None = None
    card_checked: bool = False
    events: list[HearingEvent] | None = None


@dataclass
class LookupResult:
    matches: list[Match]
    unavailable: int
    total_matches: int
    searched_by_number: bool


def canonical_number(number: str) -> str:
    text = number.strip().lower().translate(TRANSLATION)
    text = re.sub(r"^(?:дело\s*)?№?\s*", "", text)
    if not NUMBER.fullmatch(text):
        raise ValueError("Введите номер дела целиком, например 5-123/2026.")
    prefix, serial_year = re.sub(r"\s+", "", text).split("-", 1)
    serial, year = serial_year.split("/")
    return f"{prefix}-{int(serial)}/{year}"


def same_number(text: str, number: str) -> bool:
    normalized = text.lower().translate(TRANSLATION)
    return any(canonical_number(match[0]) == number for match in NUMBER.finditer(normalized))


def case_key(url: str, host: str) -> tuple[str, str] | None:
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if len(url) > 440 or parts.scheme != "https" or parts.netloc.lower() != host or parts.path != "/modules.php":
        return None
    query = parse_qs(parts.query)
    if query.get("name") != ["sud_delo"] or query.get("name_op") != ["case"]:
        return None
    for field in ("case_id", "_uid", "case_uid"):
        values = query.get(field, [])
        if len(values) == 1 and re.fullmatch(r"[\w-]{1,80}", values[0]):
            return host, values[0]
    return None


def case_links(page: str, base: str, host: str, number: str) -> dict[tuple[str, str], Match]:
    matches = {}
    for href, label in LINK.findall(page):
        if same_number(clean(label), number):
            try:
                url = absolutize(base, href)
            except ValueError:
                continue
            key = case_key(url, host)
            if key:
                matches.setdefault(key, Match(host, url))
    return matches


def parse_hearing_date(day: str, at: str) -> Hearing | None:
    try:
        parsed_day = date.fromisoformat(day) if "-" in day else datetime.strptime(day, "%d.%m.%Y").date()
    except ValueError:
        return None
    parsed_time = None
    if re.fullmatch(r"\d{1,2}:\d{2}(?::\d{2})?", at):
        try:
            hour, minute, *_ = at.split(":")
            parsed_time = time(int(hour), int(minute))
        except ValueError:
            pass
    return Hearing(parsed_day, parsed_time)


def hearing_events(page: str) -> list[HearingEvent]:
    hearings: dict[Hearing, bool] = {}
    for row in ROWS.findall(page):
        cells = [clean(cell) for cell in CELLS.findall(row)]
        if len(cells) < 3 or not re.match(r"(?:(?:предварительное\s+)?судебное\s+заседание|слушание дела)\b", cells[0], re.I):
            continue
        hearing = parse_hearing_date(cells[1], cells[2])
        if hearing:
            hearings[hearing] = hearings.get(hearing, False) or bool(CANCELLED.search(" ".join([cells[0], *cells[3:]])))
    return [HearingEvent(hearing, cancelled) for hearing, cancelled in hearings.items()]


def nearest_hearing(events: list[HearingEvent], now: datetime) -> Hearing | None:
    hearings = (event.hearing for event in events if not event.cancelled and event.hearing.is_upcoming(now))
    return min(hearings, key=Hearing.sort_key, default=None)


def saved_matches(number: str, root: Path, now: datetime) -> dict[tuple[str, str], Match]:
    matches = {}
    for folder in ("bot", "weekly-sgsn"):
        reports = sorted((root / folder).glob("*/report.csv"), reverse=True)
        for path in reports:
            try:
                with path.open(encoding="utf-8-sig", newline="") as file:
                    for row in csv.DictReader(file):
                        if not same_number(row.get("Номер дела") or "", number):
                            continue
                        url = row.get("Ссылка на карточку") or ""
                        try:
                            host = urlsplit(url).hostname or ""
                        except ValueError:
                            continue
                        key = case_key(url, host) if host in COURTS else None
                        if key:
                            match = matches.setdefault(key, Match(host, url))
                            hearing = parse_hearing_date(row.get("Дата заседания") or "", row.get("Время") or "")
                            status = row.get("Результат / статус") or ""
                            if hearing and hearing.is_upcoming(now) and not CANCELLED.search(status) and (
                                not match.saved_hearing or hearing.sort_key() < match.saved_hearing.sort_key()
                            ):
                                match.saved_hearing = hearing
            except (OSError, UnicodeError, csv.Error):
                continue
    return matches


def fetch(url: str, timeout: int = 8) -> str:
    result = subprocess.run(
        ["curl", "--fail", "--silent", "--show-error", "--location", "--max-redirs", "3",
         "--proto", "=https", "--proto-redir", "=https", "--max-time", str(timeout),
         "--max-filesize", "4000000", "-A", "Mozilla/5.0 sud-export/0.1", url],
        capture_output=True, timeout=timeout + 2, check=True,
    )
    page = result.stdout.decode("utf-8", errors="replace")
    return result.stdout.decode("windows-1251", errors="replace") if page.count("�") > 10 else page


def search_url(host: str, number: str, category: tuple[int, str | None]) -> str:
    category_id, table = category
    base = f"https://{host}/modules.php"
    if table is None:
        form_query = urlencode({"name": "sud_delo", "srv_num": 1, "name_op": "sf", "delo_id": category_id})
        page = fetch(f"{base}?{form_query}")
        field = re.search(r"<input\b[^>]*\bname\s*=\s*['\"](\w+)__CASE_NUMBERSS['\"]", page, re.I)
        if not field:
            raise ValueError("Court number field was not available")
        table = field[1]
    params = {
        "name": "sud_delo", "srv_num": 1, "name_op": "sr", "delo_id": category_id, "nc": 1,
        "case_type": 0, "new": 0, "delo_table": table, f"{table}__CASE_NUMBERSS": number,
        "Submit": "Искать",
    }
    return f"{base}?{urlencode(params)}"


def court_matches(host: str, number: str, category: tuple[int, str | None] | None, now: datetime) -> tuple[dict[tuple[str, str], Match], bool]:
    if category:
        try:
            url = search_url(host, number, category)
            page = fetch(url)
            matches = case_links(page, url, host, number)
            if matches or NO_MATCHES.search(clean(page)):
                return matches, True
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
    url = schedule_url(host, now.date())
    try:
        page = fetch(url)
    except (OSError, subprocess.SubprocessError):
        return {}, False
    matches = {}
    for row in parse_schedule(page, url, COURTS[host], now.date()):
        if not same_number(row.case_number, number):
            continue
        key = case_key(row.url, host)
        if key:
            hearing = parse_hearing_date(row.hearing_date, row.time)
            if hearing and (not hearing.is_upcoming(now) or CANCELLED.search(row.result)):
                hearing = None
            previous = matches.get(key)
            if not previous or (hearing and (not previous.hearing or hearing.sort_key() < previous.hearing.sort_key())):
                matches[key] = Match(host, row.url, hearing=hearing)
    schedule_loaded = bool(matches) or "расписание" in clean(page).lower()
    return matches, not category and schedule_loaded


def check_card(match: Match, now: datetime) -> None:
    try:
        page = fetch(match.url)
    except (OSError, subprocess.SubprocessError):
        return
    if re.search(r"<div\b[^>]*(?:class\s*=\s*['\"][^'\"]*\bcasenumber\b|id\s*=\s*['\"]cont[12]['\"])", page, re.I):
        match.card_checked = True
        events = hearing_events(page)
        if MOVEMENT.search(page):
            match.events = events
        hearing = nearest_hearing(events, now)
        if hearing and (not match.hearing or hearing.sort_key() < match.hearing.sort_key()):
            match.hearing = hearing


def find(number: str, now: datetime, root: Path = Path("output")) -> LookupResult:
    category = CATEGORIES.get(number.partition("-")[0])
    saved = saved_matches(number, root, now)
    matches = {}
    unavailable = 0
    with ThreadPoolExecutor(max_workers=8) as pool:
        for court, checked in pool.map(lambda host: court_matches(host, number, category, now), COURTS):
            matches.update(court)
            unavailable += not checked
        for key, fallback in saved.items():
            if key in matches:
                matches[key].saved_hearing = fallback.saved_hearing
            else:
                matches[key] = fallback
        shown = list(matches.values())[:MAX_RESULTS]
        list(pool.map(lambda match: check_card(match, now), shown))
    return LookupResult(shown, unavailable, len(matches), category is not None)


def format_result(number: str, result: LookupResult) -> str:
    lines = [f"Дело № {number}"]
    if len(result.matches) > 1:
        lines.append("Этот номер встречается в нескольких карточках. Сверьте суд.")
    for i, match in enumerate(result.matches, start=1):
        court = COURTS[match.host]
        lines.extend(["", f"{i}. {court}" if len(result.matches) > 1 else court])
        if match.hearing:
            lines.append(f"Ближайшее заседание — {match.hearing.label()} (ЯНАО).")
        elif match.saved_hearing and not match.card_checked:
            lines.append(f"В сохранённой выгрузке — {match.saved_hearing.label()} (ЯНАО). Сверьте дату в карточке.")
        elif match.card_checked:
            lines.append("Ближайшее заседание в карточке не указано.")
        else:
            lines.append("Проверьте дату заседания по ссылке.")
    if not result.matches:
        lines.extend(["", "В проверенных источниках совпадений нет."])
    if result.total_matches > len(result.matches):
        lines.append(f"Показано карточек — {len(result.matches)} из {result.total_matches}.")
    if not result.searched_by_number:
        lines.extend(["", "Для этого вида номера проверены расписание на сегодня и сохранённые выгрузки."])
    if result.unavailable:
        lines.extend(["", f"Сайты судов, где поиск не завершился — {result.unavailable}. Повторите поиск позже."])
    if result.matches:
        lines.extend(["", "Чтобы найти другое дело, отправьте его номер."])
    return "\n".join(lines)
