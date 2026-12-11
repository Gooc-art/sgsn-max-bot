from __future__ import annotations

import os
import re
import sqlite3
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
        yield connection


def save_registration(user_id: str, text: str) -> str:
    name = full_name(text)
    with database() as connection:
        connection.execute(
            "INSERT INTO registrations (user_id, full_name) VALUES (?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET full_name = excluded.full_name",
            (user_id, name),
        )
    return name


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
