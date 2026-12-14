from __future__ import annotations

import json
import sqlite3
from datetime import date
from pathlib import Path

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


def employee_message(user_id: str) -> str:
    schedule = load_schedule()
    with employee_registry.database() as connection:
        connection.execute("BEGIN")
        key = employee_key(connection, user_id)
    if key is None:
        return "Нажмите «Получить ID» и введите ФИО как в списке сотрудников. Если данные уже сохранены, попросите администратора проверить привязку."
    employee = schedule["employees"].get(key)
    if employee is None or not employee["periods"]:
        return f"В графике на {schedule['year']} год для вас пока нет дат отпуска."
    lines = [f"График отпусков на {schedule['year']} год", employee["name"], ""]
    for start, end in sorted(employee["periods"]):
        first = date.fromisoformat(start).strftime("%d.%m.%Y")
        last = date.fromisoformat(end).strftime("%d.%m.%Y")
        lines.append(f"• {first}" if start == end else f"• {first} – {last}")
    return "\n".join(lines)
