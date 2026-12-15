from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import time
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import case_search


DATABASE = Path("~/.config/sgsn-max-bot/case-tracking.sqlite3").expanduser()
PAGE_SIZE = 6


@contextmanager
def database():
    DATABASE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.close(os.open(DATABASE, os.O_CREAT | os.O_RDWR, 0o600))
    with closing(sqlite3.connect(DATABASE)) as connection, connection:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.executescript("""
            CREATE TABLE IF NOT EXISTS cases (
                id TEXT PRIMARY KEY, number TEXT NOT NULL, host TEXT NOT NULL, url TEXT NOT NULL,
                snapshot TEXT, checked_hour INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS subscriptions (
                case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
                user_id TEXT NOT NULL, PRIMARY KEY (case_id, user_id)
            );
            CREATE TABLE IF NOT EXISTS notifications (
                id INTEGER PRIMARY KEY, case_id TEXT NOT NULL, user_id TEXT NOT NULL,
                text TEXT NOT NULL, retry_at INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY (case_id, user_id) REFERENCES subscriptions(case_id, user_id) ON DELETE CASCADE
            );
        """)
        yield connection


def snapshot(events: list[case_search.HearingEvent]) -> str:
    return json.dumps([
        (event.hearing.day.isoformat(), event.hearing.at.isoformat() if event.hearing.at else "", event.cancelled)
        for event in events
    ])


def subscribe(user_id: str, number: str, match: case_search.Match) -> bool:
    key = case_search.case_key(match.url, match.host) if match.host in case_search.COURTS else None
    if not key:
        raise ValueError("Карточка суда недоступна.")
    params = parse_qs(urlsplit(match.url).query)
    group = params.get("delo_id", params.get("_deloId", [""]))[0]
    server = params.get("srv_num", ["1"])[0]
    case_id = hashlib.sha256("\0".join((*key, group, server)).encode()).hexdigest()[:24]
    with database() as connection:
        connection.execute(
            "INSERT OR IGNORE INTO cases (id, number, host, url, snapshot) VALUES (?, ?, ?, ?, ?)",
            (case_id, number, match.host, match.url, snapshot(match.events) if match.events is not None else None),
        )
        added = connection.execute(
            "INSERT OR IGNORE INTO subscriptions (case_id, user_id) VALUES (?, ?)", (case_id, user_id),
        )
        return bool(added.rowcount)


def unsubscribe(user_id: str, case_id: str) -> bool:
    with database() as connection:
        removed = connection.execute("DELETE FROM subscriptions WHERE case_id = ? AND user_id = ?", (case_id, user_id))
        connection.execute(
            "DELETE FROM cases WHERE id = ? AND NOT EXISTS (SELECT 1 FROM subscriptions WHERE case_id = ?)", (case_id, case_id),
        )
        return bool(removed.rowcount)


def subscriptions(user_id: str, page: int) -> list[sqlite3.Row]:
    if not DATABASE.is_file():
        return []
    with database() as connection:
        return connection.execute(
            "SELECT c.id, c.number, c.host, c.url FROM cases c JOIN subscriptions s ON s.case_id = c.id "
            "WHERE s.user_id = ? ORDER BY s.rowid DESC LIMIT ? OFFSET ?",
            (user_id, PAGE_SIZE + 1, page * PAGE_SIZE),
        ).fetchall()


def changes(previous: str, events: list[case_search.HearingEvent], now: datetime) -> list[str]:
    before = {(day, at): cancelled for day, at, cancelled in json.loads(previous)}
    cancelled_lines = []
    added = []
    active = set()
    for event in sorted(events, key=lambda event: event.hearing.sort_key()):
        hearing = event.hearing
        key = (hearing.day.isoformat(), hearing.at.isoformat() if hearing.at else "")
        known = before.get(key)
        if event.cancelled:
            if known is not True and (hearing.is_upcoming(now) or known is False and hearing.day == now.date()):
                cancelled_lines.append(f"Отменено или отложено заседание — {hearing.label()}.")
        else:
            active.add(key)
            if known is not False and hearing.is_upcoming(now):
                added.append(hearing)
    replaced = any(
        key not in active and not cancelled and (prior := case_search.parse_hearing_date(*key)) and prior.is_upcoming(now)
        for key, cancelled in before.items()
    )
    label = "Новое время заседания" if replaced else "В карточке появилось заседание"
    return [*cancelled_lines, *(f"{label} — {hearing.label()}." for hearing in added)]


def check_due(now: datetime, allowed_users: set[str]) -> None:
    if not allowed_users or not DATABASE.is_file() or now.weekday() >= 5 or not 8 <= now.hour < 20:
        return
    hour = int(now.replace(minute=0, second=0, microsecond=0).timestamp())
    deadline = time.monotonic() + hour + 3600 - now.timestamp()
    parameters = ",".join("?" for _ in allowed_users)
    with database() as connection:
        cases = connection.execute(
            f"SELECT * FROM cases WHERE checked_hour < ? AND EXISTS (SELECT 1 FROM subscriptions "
            f"WHERE case_id = cases.id AND user_id IN ({parameters})) ORDER BY checked_hour LIMIT 10",
            (hour, *allowed_users),
        ).fetchall()
    for case in cases:
        if time.monotonic() >= deadline:
            break
        if case["host"] not in case_search.COURTS or not case_search.case_key(case["url"], case["host"]):
            continue
        with database() as connection:
            claim = connection.execute(
                "UPDATE cases SET checked_hour = ? WHERE id = ? AND checked_hour < ?", (hour, case["id"], hour),
            ).rowcount
        if not claim:
            continue
        try:
            page = case_search.fetch(case["url"])
        except (OSError, subprocess.SubprocessError):
            continue
        if not case_search.MOVEMENT.search(page):
            continue
        events = case_search.hearing_events(page)
        if not events and case["snapshot"] not in {None, "[]"}:
            continue
        lines = changes(case["snapshot"], events, now) if case["snapshot"] is not None else []
        with database() as connection:
            updated = connection.execute(
                "UPDATE cases SET snapshot = ? WHERE id = ? AND checked_hour = ?", (snapshot(events), case["id"], hour),
            ).rowcount
            if updated and lines:
                title = f"Дело № {case['number']}\n{case_search.COURTS[case['host']]}"
                text = "\n".join([title, "", *lines])
                connection.execute(
                    f"INSERT INTO notifications (case_id, user_id, text) SELECT case_id, user_id, ? FROM subscriptions "
                    f"WHERE case_id = ? AND user_id IN ({parameters})",
                    (text, case["id"], *allowed_users),
                )


def claim_notification(now: int) -> sqlite3.Row | None:
    if not DATABASE.is_file():
        return None
    with database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        item = connection.execute(
            "SELECT n.id, n.user_id, n.text, c.url FROM notifications n JOIN cases c ON c.id = n.case_id "
            "WHERE n.retry_at <= ? ORDER BY n.id LIMIT 1", (now,),
        ).fetchone()
        if item:
            connection.execute("UPDATE notifications SET retry_at = ? WHERE id = ?", (now + 3600, item["id"]))
        return item


def delete_notification(notification_id: int) -> None:
    with database() as connection:
        connection.execute("DELETE FROM notifications WHERE id = ?", (notification_id,))
