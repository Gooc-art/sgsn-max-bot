from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import date
from pathlib import Path

import employee_registry


SCHEDULE_FILE = Path("~/.config/sgsn-max-bot/vacation-schedule.json").expanduser()


def load_schedule() -> dict:
    return json.loads(SCHEDULE_FILE.read_text(encoding="utf-8"))


@contextmanager
def links():
    with employee_registry.database() as connection:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS vacation_links "
            "(user_id TEXT PRIMARY KEY, name_key TEXT NOT NULL UNIQUE)"
        )
        yield connection


def link_employee(user_id: str, text: str) -> str:
    name = employee_registry.full_name(text)
    key = employee_registry.name_key(name)
    employee = load_schedule()["employees"].get(key)
    if employee is None:
        raise ValueError("Такого ФИО в графике отпусков нет.")
    try:
        with links() as connection:
            connection.execute(
                "INSERT INTO vacation_links (user_id, name_key) VALUES (?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET name_key = excluded.name_key",
                (user_id, key),
            )
    except sqlite3.IntegrityError as error:
        raise ValueError("Это ФИО уже привязано к другому MAX ID. Сначала отвяжите его.") from error
    return employee["name"]


def unlink_employee(user_id: str) -> bool:
    with links() as connection:
        return connection.execute("DELETE FROM vacation_links WHERE user_id = ?", (user_id,)).rowcount > 0


def employee_message(user_id: str) -> str:
    schedule = load_schedule()
    with links() as connection:
        link = connection.execute("SELECT name_key FROM vacation_links WHERE user_id = ?", (user_id,)).fetchone()
    if link is None:
        return f"Администратор ещё не привязал ваш MAX ID к графику отпусков. Ваш MAX ID: {user_id}."
    employee = schedule["employees"].get(link[0])
    if employee is None or not employee["periods"]:
        return f"В графике на {schedule['year']} год для вас пока нет дат отпуска."
    lines = [f"График отпусков на {schedule['year']} год", employee["name"], ""]
    for start, end in sorted(employee["periods"]):
        first = date.fromisoformat(start).strftime("%d.%m.%Y")
        last = date.fromisoformat(end).strftime("%d.%m.%Y")
        lines.append(f"• {first}" if start == end else f"• {first} – {last}")
    return "\n".join(lines)
