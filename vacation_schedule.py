from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import employee_registry


SCHEDULE_FILE = Path("~/.config/sgsn-max-bot/vacation-schedule.json").expanduser()


def load_schedule() -> dict:
    return json.loads(SCHEDULE_FILE.read_text(encoding="utf-8"))


def employee_key(connection: sqlite3.Connection, user_id: str) -> str | None:
    if connection.execute("SELECT 1 FROM vacation_revocations WHERE user_id = ?", (user_id,)).fetchone():
        return None
    link = connection.execute("SELECT name_key FROM vacation_links WHERE user_id = ?", (user_id,)).fetchone()
    if link:
        return link[0]
    registration = connection.execute("SELECT full_name FROM registrations WHERE user_id = ?", (user_id,)).fetchone()
    if not registration:
        return None
    key = employee_registry.name_key(registration[0])
    if len(employee_registry.roster_matches(connection, key)) != 1 or employee_registry.has_other_registration(connection, user_id, key):
        return None
    if connection.execute("SELECT 1 FROM vacation_links WHERE name_key = ?", (key,)).fetchone():
        return None
    return key


def link_employee(user_id: str, text: str) -> str:
    name = employee_registry.full_name(text)
    key = employee_registry.name_key(name)
    employee = load_schedule()["employees"].get(key)
    if employee is None:
        raise ValueError("Такого ФИО в графике отпусков нет.")
    try:
        with employee_registry.database() as connection:
            connection.execute("BEGIN IMMEDIATE")
            roster_names = employee_registry.roster_matches(connection, key)
            if employee_registry.has_other_registration(connection, user_id, key):
                raise ValueError("Это ФИО уже сохранено для другого MAX ID. Сначала проверьте его регистрацию.")
            connection.execute(
                "INSERT INTO vacation_links (user_id, name_key) VALUES (?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET name_key = excluded.name_key",
                (user_id, key),
            )
            connection.execute("DELETE FROM vacation_revocations WHERE user_id = ?", (user_id,))
            if len(roster_names) == 1:
                employee_registry.write_registration(connection, user_id, roster_names[0])
    except sqlite3.IntegrityError as error:
        raise ValueError("Это ФИО уже привязано к другому MAX ID. Сначала отвяжите его.") from error
    return employee["name"]


def unlink_employee(user_id: str) -> bool:
    with employee_registry.database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        if employee_key(connection, user_id) is None:
            return False
        connection.execute("DELETE FROM vacation_links WHERE user_id = ?", (user_id,))
        connection.execute("INSERT INTO vacation_revocations (user_id) VALUES (?)", (user_id,))
        return True


def employee_schedule(user_id: str) -> tuple[str, list[list[str]]]:
    schedule = load_schedule()
    with employee_registry.database() as connection:
        connection.execute("BEGIN")
        key = employee_key(connection, user_id)
    if key is None:
        return "Нажмите «Получить ID» и введите ФИО как в списке сотрудников. Если данные уже сохранены, попросите администратора проверить привязку.", []
    employee = schedule["employees"].get(key)
    if employee is None or not employee["periods"]:
        return f"В графике на {schedule['year']} год для вас пока нет дат отпуска.", []
    periods = sorted(employee["periods"])
    lines = [f"График отпусков на {schedule['year']} год", employee["name"], ""]
    lines.extend(f"• {format_period(start, end)}" for start, end in periods)
    return "\n".join(lines), periods


def calendar_ics(user_id: str, periods: list[list[str]]) -> bytes:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//SGSN YANAO//MAX Bot Vacation Calendar//RU", "CALSCALE:GREGORIAN"]
    for start, end in periods:
        uid = uuid5(NAMESPACE_URL, f"sgsn-max-bot/vacation/{user_id}/{start}")
        first = date.fromisoformat(start).strftime("%Y%m%d")
        # iCalendar all-day events end on the day after the last included date.
        exclusive_end = (date.fromisoformat(end) + timedelta(days=1)).strftime("%Y%m%d")
        lines.extend([
            "BEGIN:VEVENT",
            f"UID:{uid}@sgsn-max-bot",
            f"DTSTAMP:{stamp}",
            f"DTSTART;VALUE=DATE:{first}",
            f"DTEND;VALUE=DATE:{exclusive_end}",
            "SUMMARY:Отпуск",
            "END:VEVENT",
        ])
    lines.append("END:VCALENDAR")
    return ("\r\n".join(lines) + "\r\n").encode("utf-8")


def format_period(start: str, end: str) -> str:
    first = date.fromisoformat(start).strftime("%d.%m.%Y")
    if start == end:
        return first
    last = date.fromisoformat(end).strftime("%d.%m.%Y")
    return f"{first} – {last}"


def due_reminders(user_ids: set[str], today: date) -> list[tuple[str, str, str]]:
    try:
        employees = load_schedule()["employees"]
    except FileNotFoundError:
        return []
    today_iso = today.isoformat()
    last_due = (today + timedelta(days=14)).isoformat()
    result = []
    with employee_registry.database() as connection:
        connection.execute("BEGIN")
        for user_id in sorted(user_ids):
            employee = employees.get(employee_key(connection, user_id))
            if employee:
                result.extend(
                    (user_id, start, end)
                    for start, end in sorted(employee["periods"])
                    if today_iso < start <= last_due
                )
    return result


def claim_reminder(user_id: str, start: str, now: int, retry_at: int) -> bool:
    with employee_registry.database() as connection:
        return connection.execute(
            "INSERT INTO vacation_reminders (user_id, start_date, retry_at) VALUES (?, ?, ?) "
            "ON CONFLICT(user_id, start_date) DO UPDATE SET retry_at = excluded.retry_at "
            "WHERE vacation_reminders.sent = 0 AND vacation_reminders.retry_at <= ?",
            (user_id, start, retry_at, now),
        ).rowcount == 1


def mark_reminder_sent(user_id: str, start: str, retry_at: int) -> None:
    with employee_registry.database() as connection:
        connection.execute(
            "UPDATE vacation_reminders SET sent = 1 WHERE user_id = ? AND start_date = ? AND retry_at = ?",
            (user_id, start, retry_at),
        )
