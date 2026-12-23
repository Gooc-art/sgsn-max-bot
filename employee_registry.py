from __future__ import annotations

import os
import re
import sqlite3
import sys
import unicodedata
from collections import Counter
from contextlib import closing, contextmanager
from pathlib import Path


DATABASE = Path("~/.config/sgsn-max-bot/employees.sqlite3").expanduser()


def full_name(text: str) -> str:
    if len(text.splitlines()) > 1:
        raise ValueError("Введите одно ФИО в одной строке.")
    name = " ".join(unicodedata.normalize("NFC", text).split())
    words = name.split()
    if not 2 <= len(words) <= 8 or len(name) > 160:
        raise ValueError("Укажите фамилию, имя и отчество, если оно есть.")
    if not all(part.isalpha() for word in words for part in re.split(r"[-‐‑'’]", word)):
        raise ValueError("В ФИО допустимы только буквы, пробелы, дефисы и апострофы.")
    return name


def name_key(name: str) -> str:
    return name.casefold().replace("ё", "е").replace("‐", "-").replace("‑", "-").replace("’", "'")


@contextmanager
def database():
    DATABASE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.close(os.open(DATABASE, os.O_CREAT | os.O_RDWR, 0o600))
    with closing(sqlite3.connect(DATABASE)) as connection, connection:
        connection.execute("CREATE TABLE IF NOT EXISTS registrations (user_id TEXT PRIMARY KEY, full_name TEXT NOT NULL)")
        connection.execute("CREATE TABLE IF NOT EXISTS roster (full_name TEXT NOT NULL)")
        connection.execute("CREATE TABLE IF NOT EXISTS registration_requests (user_id TEXT PRIMARY KEY, expires_at INTEGER NOT NULL)")
        connection.execute("CREATE TABLE IF NOT EXISTS vacation_links (user_id TEXT PRIMARY KEY, name_key TEXT NOT NULL UNIQUE)")
        connection.execute("CREATE TABLE IF NOT EXISTS vacation_revocations (user_id TEXT PRIMARY KEY)")
        connection.execute(
            "CREATE TABLE IF NOT EXISTS vacation_reminders ("
            "user_id TEXT NOT NULL, start_date TEXT NOT NULL, retry_at INTEGER NOT NULL, "
            "sent INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (user_id, start_date))"
        )
        yield connection


def chat_menu(user_id: str) -> str | None:
    if not user_id:
        return None
    try:
        with database() as connection:
            _ensure_chat_menus(connection)
            row = connection.execute("SELECT mid FROM chat_menus WHERE user_id = ?", (user_id,)).fetchone()
            return row[0] if row else None
    except (OSError, sqlite3.Error) as error:
        print(f"Chat menu state unavailable: {type(error).__name__}", file=sys.stderr)
        return None


def save_chat_menu(user_id: str, mid: str) -> None:
    if not user_id:
        return
    try:
        with database() as connection:
            _ensure_chat_menus(connection)
            connection.execute(
                "INSERT INTO chat_menus VALUES (?, ?) ON CONFLICT(user_id) DO UPDATE SET mid = excluded.mid",
                (user_id, mid),
            )
    except (OSError, sqlite3.Error) as error:
        print(f"Chat menu state not saved: {type(error).__name__}", file=sys.stderr)


def _ensure_chat_menus(connection: sqlite3.Connection) -> None:
    connection.execute("CREATE TABLE IF NOT EXISTS chat_menus (user_id TEXT PRIMARY KEY, mid TEXT NOT NULL)")


def roster_matches(connection: sqlite3.Connection, key: str) -> list[str]:
    return [name for name, in connection.execute("SELECT full_name FROM roster") if name_key(name) == key]


def has_other_registration(connection: sqlite3.Connection, user_id: str, key: str) -> bool:
    return any(
        name_key(name) == key
        for name, in connection.execute("SELECT full_name FROM registrations WHERE user_id != ?", (user_id,))
    )


def write_registration(connection: sqlite3.Connection, user_id: str, name: str) -> None:
    connection.execute(
        "INSERT INTO registrations (user_id, full_name) VALUES (?, ?) "
        "ON CONFLICT(user_id) DO UPDATE SET full_name = excluded.full_name",
        (user_id, name),
    )


def begin_registration(user_id: str, now: int) -> None:
    with database() as connection:
        connection.execute("DELETE FROM registration_requests WHERE expires_at <= ?", (now,))
        connection.execute(
            "INSERT INTO registration_requests (user_id, expires_at) VALUES (?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET expires_at = excluded.expires_at",
            (user_id, now + 3600),
        )


def registration_pending(user_id: str, now: int) -> bool:
    if not DATABASE.is_file():
        return False
    with database() as connection:
        return connection.execute(
            "SELECT 1 FROM registration_requests WHERE user_id = ? AND expires_at > ?", (user_id, now),
        ).fetchone() is not None


def cancel_registration(user_id: str) -> None:
    if DATABASE.is_file():
        with database() as connection:
            connection.execute("DELETE FROM registration_requests WHERE user_id = ?", (user_id,))


def save_registration(user_id: str, text: str) -> str:
    key = name_key(full_name(text))
    with database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        matches = roster_matches(connection, key)
        if not matches:
            if not connection.execute("SELECT 1 FROM roster LIMIT 1").fetchone():
                raise ValueError("Список сотрудников пока не загружен. Обратитесь к администратору.")
            raise ValueError("ФИО нет в списке сотрудников. Проверьте написание и пришлите полное ФИО ещё раз.")
        if len(matches) > 1 or has_other_registration(connection, user_id, key):
            raise ValueError("ФИО требует проверки. Обратитесь к администратору для привязки вашего MAX ID.")
        if connection.execute(
            "SELECT 1 FROM vacation_links WHERE (user_id = ? AND name_key != ?) OR (user_id != ? AND name_key = ?)",
            (user_id, key, user_id, key),
        ).fetchone():
            raise ValueError("Для изменения подтверждённой привязки обратитесь к администратору.")
        current = connection.execute("SELECT full_name FROM registrations WHERE user_id = ?", (user_id,)).fetchone()
        if current and name_key(current[0]) != key and roster_matches(connection, name_key(current[0])):
            raise ValueError("Для изменения зарегистрированного ФИО обратитесь к администратору.")
        write_registration(connection, user_id, matches[0])
        connection.execute("DELETE FROM registration_requests WHERE user_id = ?", (user_id,))
    return matches[0]


def replace_roster(text: str) -> int:
    names = []
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            names.append(full_name(line))
        except ValueError as exc:
            raise ValueError(f"Строка {number}. {exc}") from exc
    if not names:
        raise ValueError("Список пуст. Пришлите ФИО, по одному на строку.")
    with database() as connection:
        connection.execute("DELETE FROM roster")
        connection.executemany("INSERT INTO roster (full_name) VALUES (?)", ((name,) for name in names))
    return len(names)


def comparison_rows() -> list[list[str]]:
    with database() as connection:
        connection.execute("BEGIN")
        registrations = connection.execute("SELECT user_id, full_name FROM registrations").fetchall()
        roster = [row[0] for row in connection.execute("SELECT full_name FROM roster")]

    registered_counts = Counter(name_key(name) for _, name in registrations)
    roster_counts = Counter(map(name_key, roster))
    rows = []
    for user_id, name in registrations:
        key = name_key(name)
        if registered_counts[key] > 1 or roster_counts[key] > 1:
            status = "Несколько записей с этим ФИО"
        elif not roster:
            status = "Список не загружен"
        elif key in roster_counts:
            status = "Совпало по ФИО"
        else:
            status = "ФИО нет в списке"
        rows.append([name, user_id, status])
    rows.extend([name, "", "ID не получен"] for name in roster if name_key(name) not in registered_counts)
    return [["ФИО", "MAX ID", "Результат сверки"], *sorted(rows, key=lambda row: (name_key(row[0]), row[1]))]


def registered_rows() -> list[list[str]]:
    header, *rows = comparison_rows()
    return [header, *(row for row in rows if row[1])]


def roster_names() -> list[str]:
    with database() as connection:
        return [name for name, in connection.execute("SELECT full_name FROM roster")]
