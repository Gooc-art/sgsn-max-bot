"""Read-only synchronization of the 2026 OKR dashboard from DiTable."""
from __future__ import annotations

import json
import math
import os
import re
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from statistics import mean
from zoneinfo import ZoneInfo

import ditable
import okr_storage


YEAR = 2026
QUALITY_TARGET = 100
TIMEZONE = ZoneInfo("Asia/Yekaterinburg")
SYNC_HOURS = (8, 14)
STATE_DIR = Path("~/.config/sgsn-max-bot").expanduser()
TOKEN_FILE = STATE_DIR / "ditable-source.token"
SNAPSHOT = STATE_DIR / "okr-snapshot.json"
MAX_SNAPSHOT_BYTES = 2 * 1024 * 1024
TABLE_PREFIXES = {"quality": "1_2", "orders": "1_3", "builders": "3_3"}
REQUIRED_COLUMNS = {
    "quality": {"Дата вручения знака качества"},
    "orders": {"Дата приказа", "ЗОС/Отказ", "Кол-во дней с завершения проверки до выдачи ЗОС"},
    "builders": {"Период проведения", "Наименование застройщика", "Количество баллов по результатам рейтинга", "уник_застр"},
}
EMPTY_VALUES = {"", "-", "—", "нет", "отсутствует", "не аннулирован", "не аннулировано"}


def text(value: object) -> str:
    return " ".join(str(value).split()) if value is not None else ""


def has_value(value: object) -> bool:
    return text(value).casefold() not in EMPTY_VALUES


def field(row: dict, prefix: str) -> str:
    return next((text(value) for name, value in row.items() if name.startswith(prefix)), "")


def dates_in(value: object) -> list[date]:
    dates = []
    for match in re.finditer(r"(?<!\d)(?:(\d{4})-(\d{2})-(\d{2})|(\d{1,2})[./](\d{1,2})[./](\d{2,4}))(?!\d)", text(value)):
        yyyy, mm, dd, day, month, year = match.groups()
        if yyyy is None:
            yyyy = f"20{year}" if len(year) == 2 else year
            mm, dd = month, day
        try:
            dates.append(date(int(yyyy), int(mm), int(dd)))
        except ValueError:
            continue
    return dates


def display_date(value: object) -> str:
    return value.strftime("%d.%m.%Y") if isinstance(value, date) else text(value)


def item(title: str, details: list[str], status: str, tone: str) -> dict:
    return {"title": title, "description": " · ".join(filter(None, details)), "status": status, "tone": tone}


def quality_report(rows: list[dict]) -> dict:
    awarded_sites = set()
    records = []
    for row in rows:
        issue_dates = dates_in(row.get("Дата вручения знака качества"))
        if not issue_dates or issue_dates[0].year != YEAR:
            continue
        name = field(row, "Наименование объекта капитального строительства")
        address = field(row, "Адрес (местоположение) объекта")
        unique_key = (name.casefold(), address.casefold()) if name else (row["_id"], "")
        awarded_sites.add(unique_key)
        cancellation = field(row, "Информация об аннулировании знака качества")
        revoked = has_value(cancellation)
        records.append((issue_dates[0], item(
            name or "Площадка без названия",
            [address, f"Вручён {display_date(issue_dates[0])}",
             field(row, "Номер и дата разрешения на строительство"),
             cancellation if revoked else ""],
            "Аннулирован" if revoked else "Вручён",
            "risk" if revoked else "good",
        )))
    records.sort(key=lambda pair: pair[0], reverse=True)
    return {
        "awarded": len(awarded_sites), "target": QUALITY_TARGET,
        "records": [record for _, record in records],
    }


def order_report(rows: list[dict]) -> dict:
    records, durations = [], []
    quarters = [0, 0, 0, 0]
    refusals = 0
    for row in rows:
        order_dates = dates_in(row.get("Дата приказа"))
        if not order_dates or order_dates[0].year != YEAR:
            continue
        order_date = order_dates[0]
        outcome = text(row.get("ЗОС/Отказ")).casefold()
        is_refusal = "отказ" in outcome
        is_issued = not is_refusal and ("зос" in outcome or "выдан" in outcome)
        if is_refusal:
            refusals += 1
        if is_issued:
            quarters[(order_date.month - 1) // 3] += 1
        days = row.get("Кол-во дней с завершения проверки до выдачи ЗОС")
        valid_duration = is_issued and type(days) in {int, float} and math.isfinite(days) and days >= 0
        if valid_duration:
            durations.append(days)
        act_number = text(row.get("Номер акта итоговой проверки"))
        act_date = display_date(row.get("Дата выдачи акта итоговой проверки"))
        status = "ЗОС выдано" if is_issued else "Отказ" if is_refusal else "Исход не указан"
        records.append((order_date, item(
            text(row.get("Краткое наименование приказа")) or f"Приказ {text(row.get('Номер приказа'))}".strip(),
            [f"Приказ от {display_date(order_date)}",
             f"Акт № {act_number} от {act_date}" if act_number and act_date else act_number or act_date,
             f"Срок выдачи по реестру {days:g} дн." if valid_duration else ""],
            status, "good" if is_issued else "risk" if is_refusal else "neutral",
        )))
    records.sort(key=lambda pair: pair[0], reverse=True)
    return {
        "issued": sum(quarters), "refusals": refusals, "quarters": quarters,
        "average_days": round(mean(durations), 1) if durations else None,
        "records": [record for _, record in records],
    }


def builder_report(rows: list[dict]) -> dict:
    records = []
    official_ratings: dict[str, set[int | float]] = {}
    for row in rows:
        period = text(row.get("Период проведения"))
        if not re.search(rf"(?<!\d){YEAR}(?!\d)", period):
            continue
        name = text(row.get("Наименование застройщика"))
        score = row.get("Количество баллов по результатам рейтинга")
        rated = type(score) in {int, float} and 0 <= score <= 100
        if row.get("уник_застр") is True and name and rated:
            official_ratings.setdefault(name.casefold(), set()).add(score)
        order = text(row.get("Предписание (дата, №), срок исполнения"))
        violations = row.get("Количество выявленных нарушений (по акту КНМ)")
        status = "Есть предписание" if has_value(order) else "Есть нарушения" if violations else "100 баллов" if score == 100 else "Мероприятие"
        records.append(item(
            name or "Застройщик не указан",
            [text(row.get("Наименование объекта долевого строительства, адрес")), period,
             text(row.get("Дата, учётный № акта в ЕРКНМ")), f"{score:g} баллов" if rated else "",
             f"Нарушений по акту {violations}" if type(violations) is int else "",
             f"Предписание {order}" if has_value(order) else ""],
            status, "attention" if has_value(order) or violations else "good" if score == 100 else "neutral",
        ))
    agreed_ratings = [next(iter(scores)) for scores in official_ratings.values() if len(scores) == 1]
    return {
        "rated": len(agreed_ratings), "perfect": agreed_ratings.count(100),
        "conflicts": len(official_ratings) - len(agreed_ratings), "records": records,
    }


def sync_window(now: datetime) -> tuple[datetime, datetime]:
    today = now.astimezone(TIMEZONE).replace(hour=0, minute=0, second=0, microsecond=0)
    slots = [today + timedelta(days=offset, hours=hour) for offset in (-1, 0, 1) for hour in SYNC_HOURS]
    return max(slot for slot in slots if slot <= now), min(slot for slot in slots if slot > now)


def make_snapshot(client: ditable.Ditable, slot: datetime) -> dict:
    tables = client.base_request("GET", "/metadata/")["metadata"]["tables"]
    rows_by_section = {}
    for section, prefix in TABLE_PREFIXES.items():
        matches = [table for table in tables if table["name"].startswith((f"{prefix}_", f"{prefix} "))]
        if len(matches) != 1:
            raise ValueError(f"Expected one OKR table for {section}")
        table = matches[0]
        if not REQUIRED_COLUMNS[section].issubset(column["name"] for column in table["columns"]):
            raise ValueError(f"Missing OKR columns for {section}")
        rows_by_section[section] = client.list_rows(table["name"])
    return {
        "year": YEAR,
        "updated_at": datetime.now(TIMEZONE).isoformat(timespec="seconds"),
        "slot": slot.isoformat(timespec="seconds"),
        "quality": quality_report(rows_by_section["quality"]),
        "orders": order_report(rows_by_section["orders"]),
        "builders": builder_report(rows_by_section["builders"]),
    }


def read_snapshot(path: Path) -> dict | None:
    try:
        snapshot = json.loads(path.read_bytes())
        return snapshot if isinstance(snapshot, dict) else None
    except (OSError, ValueError):
        return None


def write_snapshot(path: Path, snapshot: dict) -> None:
    data = json.dumps(snapshot, ensure_ascii=False, allow_nan=False).encode()
    if len(data) > MAX_SNAPSHOT_BYTES:
        raise ValueError("OKR snapshot exceeds the size limit")
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
        try:
            handle.write(data)
            handle.close()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, new_url):
        return None


def web_url() -> str:
    url = os.environ.get("SGSN_OKR_WEB_URL", "").strip()
    try:
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme == "https" and parsed.hostname and parsed.username is None and not (parsed.query or parsed.fragment):
            return url.rstrip("/")
    except ValueError:
        pass
    return ""


def mini_app_username() -> str:
    username = os.environ.get("SGSN_OKR_MAX_BOT_USERNAME", "").strip().removeprefix("@")
    return username if web_url() and re.fullmatch(r"[A-Za-z0-9._-]{1,64}", username) else ""


def mini_app_link(payload: str = "okr") -> str:
    username = mini_app_username()
    if username and re.fullmatch(r"[A-Za-z0-9_-]{1,512}", payload):
        return f"https://max.ru/{username}?startapp={payload}"
    return ""


def publish(snapshot: dict) -> None:
    url = web_url()
    storage = okr_storage.configured_storage()
    if storage:
        frontend = urllib.parse.urlsplit(url)
        if (frontend.hostname == f"{storage.bucket}.{okr_storage.HOST}"
                or (frontend.hostname == okr_storage.HOST and frontend.path.split("/")[1:2] == [storage.bucket])):
            raise ValueError("The OKR data bucket must be separate from the public frontend")
        okr_storage.put_snapshot(storage, snapshot, MAX_SNAPSHOT_BYTES, urllib.request.build_opener(NoRedirect()))
        return
    ingest_token = os.environ.get("SGSN_OKR_INGEST_TOKEN", "").strip()
    if not url or not ingest_token:
        return
    request = urllib.request.Request(
        f"{url}/api/sync", method="POST",
        data=json.dumps(snapshot, ensure_ascii=False, allow_nan=False).encode(),
        headers={"Content-Type": "application/json"},
    )
    request.add_unredirected_header("Authorization", f"Bearer {ingest_token}")
    with urllib.request.build_opener(NoRedirect()).open(request, timeout=20) as response:
        if response.status != 204:
            raise RuntimeError(f"Unexpected OKR sync response {response.status}")


NADZOR_REGISTRY_TOKEN = STATE_DIR / "ditable-objects.token"
NADZOR_PRESCRIPTIONS_SQL = "SELECT COUNT(*) AS count FROM `Предписания`"


def prescription_total(client: ditable.Ditable) -> int:
    result = client.base_request(
        "POST", "/sql/", {"sql": NADZOR_PRESCRIPTIONS_SQL, "convert_keys": True},
    )["results"]
    if not isinstance(result, list) or len(result) != 1 or not isinstance(result[0], dict):
        raise ValueError("Invalid prescription total response")
    total = result[0].get("count")
    if type(total) is not int or not 0 <= total < 2**53:
        raise ValueError("Invalid prescription total")
    return total


OBJECT_STATUS = "Статус строительства"
OBJECT_STATUS_SQL = "SELECT `Статус строительства`, COUNT(*) AS count FROM `Объекты` GROUP BY `Статус строительства` LIMIT 501"
ZOS_MENTION = re.compile(r"\bзос\b")
ISSUE = r"(?:выда(?:н|но|на|ны)|получ(?:ен|ена|ено|ены)|оформлен[оаы]?)"
SEP = r"[\s:;,.—–()\-]*"
ISSUED_ZOS = re.compile(rf"\b(?:зос{SEP}{ISSUE}|{ISSUE}{SEP}зос)\b")
UNVERIFIED_ZOS = re.compile(
    r"\b(?:не[\s\-]+(?:выда\w*|получ\w*|оформ\w*)|без\s+зос|отказ\w*|"
    r"ожида\w*|план\w*|заявлен\w*|направлен\w*|подан\w*|"
    r"выдач\w*\s+(?:будет|запланирована))\b"
)


def count_objects_without_recorded_zos(client: ditable.Ditable) -> int:
    result = client.base_request(
        "POST", "/sql/", {"sql": OBJECT_STATUS_SQL, "convert_keys": True},
    )["results"]
    if not isinstance(result, list) or len(result) > 500:
        raise ValueError("Invalid grouped object count")
    total = 0
    for row in result:
        if not isinstance(row, dict):
            raise ValueError("Invalid object status group")
        status, count = row.get(OBJECT_STATUS), row.get("count")
        if type(count) is not int or count < 1:
            raise ValueError("Invalid object group size")
        if not isinstance(status, str) or not status.strip():
            raise ValueError("Object status classification is incomplete")
        normalized = " ".join(status.casefold().replace("ё", "е").split())
        if ZOS_MENTION.search(normalized):
            if UNVERIFIED_ZOS.search(normalized) or not ISSUED_ZOS.search(normalized):
                raise ValueError("Unverified ZOS status")
        else:
            total += count
    if not 0 <= total < 2**53:
        raise ValueError("Invalid object total")
    return total


def sync_oversight(snapshot: dict) -> dict:
    try:
        token = NADZOR_REGISTRY_TOKEN.read_text(encoding="utf-8").strip()
        if not token:
            return snapshot
        client = ditable.Ditable(token)
        count = prescription_total(client)
    except Exception as error:
        # Keep the existing OKR sections online if the separate registry is unavailable.
        print(f"OKR oversight sync error: {type(error).__name__}", file=sys.stderr)
        return snapshot
    oversight = {"prescriptions": count}
    try:
        oversight["objects"] = count_objects_without_recorded_zos(client)
    except Exception as error:
        print(f"OKR object status sync error: {type(error).__name__}", file=sys.stderr)
    return {**snapshot, "oversight": oversight}


def synchronize(slot: datetime) -> dict:
    current = read_snapshot(SNAPSHOT)
    if current and current.get("slot") == slot.isoformat(timespec="seconds"):
        cached = current.get("oversight") or {}
        if any(type(cached.get(key)) is not int for key in ("prescriptions", "objects")):
            enriched = sync_oversight(current)
            if enriched is not current:
                write_snapshot(SNAPSHOT, enriched)
                return enriched
        return current
    token = TOKEN_FILE.read_text(encoding="utf-8").strip()
    if not token:
        raise ValueError("DiTable OKR token is empty")
    current = sync_oversight(make_snapshot(ditable.Ditable(token), slot))
    write_snapshot(SNAPSHOT, current)
    return current


def sync_forever() -> None:
    while True:
        now = datetime.now(TIMEZONE)
        slot, next_slot = sync_window(now)
        try:
            publish(synchronize(slot))
        except Exception as error:
            print(f"OKR sync error: {type(error).__name__}", file=sys.stderr)
        time.sleep(max(1, (next_slot - datetime.now(TIMEZONE)).total_seconds()))


def allowed_viewers(config: str) -> set[str]:
    return {user_id for user_id in re.split(r"[,\s]+", config) if re.fullmatch(r"[1-9][0-9]{0,18}", user_id)}


def publish_viewers_forever(get_viewers) -> None:
    """Refresh a private copy of the exact set authorized by the bot."""
    while True:
        try:
            storage = okr_storage.configured_storage()
            if storage:
                viewer_storage = replace(storage, object_key="okr-viewers.json")
                payload = {"updated_at": int(time.time()), "max_user_ids": sorted(get_viewers())}
                okr_storage.put_snapshot(
                    viewer_storage, payload, 65536,
                    urllib.request.build_opener(NoRedirect()),
                )
        except Exception as error:
            print(f"OKR access sync error: {type(error).__name__}", file=sys.stderr)
        time.sleep(60)
