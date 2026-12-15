from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing, contextmanager
from enum import Enum
from pathlib import Path


DATABASE = Path("~/.config/sgsn-max-bot/polls.sqlite3").expanduser()
PAGE_SIZE = 6


class VoteResult(Enum):
    ACCEPTED = "Голос учтён. Спасибо!"
    ALREADY_RECORDED = "Ваш голос уже учтён."
    CLOSED = "Опрос закрыт."
    INVALID_CHOICE = "Такого варианта ответа нет."
    INELIGIBLE = "Этот опрос вам недоступен."


@contextmanager
def database():
    DATABASE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.close(os.open(DATABASE, os.O_CREAT | os.O_RDWR, 0o600))
    with closing(sqlite3.connect(DATABASE)) as connection, connection:
        connection.row_factory = sqlite3.Row
        connection.executescript("""
            CREATE TABLE IF NOT EXISTS polls (
                id TEXT PRIMARY KEY, question TEXT NOT NULL, options TEXT NOT NULL,
                closed INTEGER NOT NULL DEFAULT 0, audience_source TEXT
            );
            CREATE TABLE IF NOT EXISTS poll_members (
                poll_id TEXT NOT NULL, user_id TEXT NOT NULL, full_name TEXT NOT NULL,
                delivery TEXT NOT NULL DEFAULT 'pending', choice INTEGER,
                PRIMARY KEY (poll_id, user_id)
            );
        """)
        yield connection


def publish(poll_id: str, question: str, options: list[str]) -> None:
    with database() as connection:
        connection.execute(
            "INSERT OR IGNORE INTO polls (id, question, options) VALUES (?, ?, ?)",
            (poll_id, question, json.dumps(options, ensure_ascii=False)),
        )


def pending_audience() -> str | None:
    with database() as connection:
        row = connection.execute(
            "SELECT id FROM polls WHERE closed = 0 AND audience_source IS NULL ORDER BY rowid LIMIT 1"
        ).fetchone()
    return row["id"] if row else None


def set_audience(poll_id: str, members: dict[str, str], source: str) -> None:
    with database() as connection:
        updated = connection.execute(
            "UPDATE polls SET audience_source = ? WHERE id = ? AND closed = 0 AND audience_source IS NULL",
            (source, poll_id),
        )
        if updated.rowcount:
            connection.executemany(
                "INSERT INTO poll_members (poll_id, user_id, full_name) VALUES (?, ?, ?)",
                ((poll_id, user_id, name) for user_id, name in members.items()),
            )


def list_polls(user_id: str, admin: bool, page: int) -> list[sqlite3.Row]:
    with database() as connection:
        if admin:
            return connection.execute(
                "SELECT id, question, closed FROM polls ORDER BY rowid DESC LIMIT ? OFFSET ?",
                (PAGE_SIZE + 1, page * PAGE_SIZE),
            ).fetchall()
        return connection.execute(
            "SELECT p.id, p.question, p.closed FROM polls p JOIN poll_members m ON m.poll_id = p.id "
            "WHERE m.user_id = ? AND p.closed = 0 ORDER BY p.rowid DESC LIMIT ? OFFSET ?",
            (user_id, PAGE_SIZE + 1, page * PAGE_SIZE),
        ).fetchall()


def details(poll_id: str, user_id: str, admin: bool) -> tuple[sqlite3.Row, list[sqlite3.Row]] | None:
    with database() as connection:
        connection.execute("BEGIN")
        poll = connection.execute("SELECT * FROM polls WHERE id = ?", (poll_id,)).fetchone()
        if not poll:
            return None
        if admin:
            members = connection.execute(
                "SELECT full_name, delivery, choice FROM poll_members WHERE poll_id = ? ORDER BY full_name", (poll_id,),
            ).fetchall()
        else:
            members = connection.execute(
                "SELECT choice FROM poll_members WHERE poll_id = ? AND user_id = ?", (poll_id, user_id),
            ).fetchall()
            if not members:
                return None
    return poll, members


def vote(poll_id: str, user_id: str, choice: int) -> VoteResult:
    with database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        poll = connection.execute("SELECT closed, options FROM polls WHERE id = ?", (poll_id,)).fetchone()
        if not poll or poll["closed"]:
            return VoteResult.CLOSED
        if not 0 <= choice < len(json.loads(poll["options"])):
            return VoteResult.INVALID_CHOICE
        member = connection.execute(
            "SELECT choice FROM poll_members WHERE poll_id = ? AND user_id = ?", (poll_id, user_id),
        ).fetchone()
        if not member:
            return VoteResult.INELIGIBLE
        if member["choice"] is not None:
            return VoteResult.ALREADY_RECORDED
        connection.execute(
            "UPDATE poll_members SET choice = ? WHERE poll_id = ? AND user_id = ?", (choice, poll_id, user_id),
        )
    return VoteResult.ACCEPTED


def close(poll_id: str) -> None:
    with database() as connection:
        connection.execute("UPDATE polls SET closed = 1 WHERE id = ?", (poll_id,))
        connection.execute(
            "UPDATE poll_members SET delivery = 'cancelled' WHERE poll_id = ? AND delivery = 'pending'", (poll_id,),
        )


def claim_notification() -> sqlite3.Row | None:
    with database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        job = connection.execute(
            "SELECT p.id, p.question, p.options, m.user_id FROM poll_members m JOIN polls p ON p.id = m.poll_id "
            "WHERE m.delivery = 'pending' AND p.closed = 0 ORDER BY p.rowid, m.user_id LIMIT 1"
        ).fetchone()
        if job:
            connection.execute(
                "UPDATE poll_members SET delivery = 'sending' WHERE poll_id = ? AND user_id = ?",
                (job["id"], job["user_id"]),
            )
    return job


def finish_notification(poll_id: str, user_id: str, state: str) -> None:
    with database() as connection:
        connection.execute(
            "UPDATE poll_members SET delivery = ? WHERE poll_id = ? AND user_id = ? AND delivery = 'sending'",
            (state, poll_id, user_id),
        )


def recover_notifications() -> None:
    with database() as connection:
        # A restart during the MAX request leaves delivery uncertain. Avoid sending a second message.
        connection.execute("UPDATE poll_members SET delivery = 'unknown' WHERE delivery = 'sending'")
