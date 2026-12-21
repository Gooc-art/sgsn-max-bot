"""Validate the assignments base and connect it to the BOTSGSN service."""

from __future__ import annotations

import hmac
import os
import re
import subprocess
import time
import urllib.error
from pathlib import Path

from connect_okr_storage import (
    SERVICE, SetupError, install_settings, previous_content, restart_bot, service_environment, write_private,
)

import assignments
import ditable
import okr_data


TOKEN_NAME = "SGSN_ASSIGNMENTS_DITABLE_API_TOKEN"
ENV_FILE = okr_data.STATE_DIR / "assignments.env"
DROP_IN = Path.home() / ".config" / "systemd" / "user" / f"{SERVICE}.d" / "zz-assignments.conf"
FIELDS = {
    assignments.UNITS: {"Название": "text"},
    assignments.EMPLOYEES: {"ФИО": "text", "Управление": "link", assignments.MAX_ID: "text"},
    assignments.TASKS: {
        "Поручение": "text", "Исполнитель": "link", "Состояние": "single-select",
        assignments.PROGRESS: "single-select", assignments.COMMENT: "long-text",
    },
    "Отчёты": {"Поручение": "link", "Вид": "single-select"},
}


def check_base(token: str) -> None:
    client = ditable.Ditable(token)
    access = client.authenticate()
    if access.get("permission") in {"r", "read", "read-only"}:
        raise SetupError("The assignments base API token needs read and write access.")
    tables = {
        table["name"]: {column["name"]: column["type"] for column in table["columns"]}
        for table in client.base_request("GET", "/metadata/")["metadata"]["tables"]
    }
    if any(not tables.get(name, {}).items() >= columns.items() for name, columns in FIELDS.items()):
        raise SetupError("The API token does not point to the adapted assignments base.")
    client.list_rows(assignments.EMPLOYEES)
    print("::notice::The expected DiTable assignments schema and the employee table are accessible.")


def active_token_matches(token: str) -> bool:
    return hmac.compare_digest(service_environment().get(TOKEN_NAME, "").encode(), token.encode())


def connect(token: str) -> None:
    check_base(token)
    if active_token_matches(token):
        print("::notice::The running BOTSGSN service already has the assignments base token.")
        return
    files = (
        (ENV_FILE, f"{TOKEN_NAME}={token}\n".encode(), "assignments environment file"),
        (DROP_IN, b"[Service]\nEnvironmentFile=%h/.config/sgsn-max-bot/assignments.env\n", "assignments systemd drop-in"),
    )
    previous = {path: previous_content(path, label) for path, _, label in files}
    installed = []
    try:
        for path, content, label in files:
            install_settings(path, content, label)
            installed.append(path)
        restart_bot()
        for _ in range(5):
            try:
                if active_token_matches(token):
                    print("::notice::The running BOTSGSN service loaded the DiTable assignments token.")
                    return
            except (OSError, SetupError):
                pass
            time.sleep(1)
        raise SetupError("The running BOTSGSN service did not load the new assignments settings.")
    except Exception:
        for path in reversed(installed):
            try:
                if previous[path] is None:
                    path.unlink(missing_ok=True)
                else:
                    write_private(path, previous[path])
            except OSError:
                print("::error::Failed to restore one of the previous assignments settings.")
        if len(installed) == len(files):
            try:
                restart_bot()
            except subprocess.CalledProcessError:
                print("::error::Failed to restart the bot after restoring its previous assignments settings.")
        raise


if __name__ == "__main__":
    token = os.environ.pop(TOKEN_NAME, "").strip()
    try:
        if not re.fullmatch(r"[A-Za-z0-9._+/=-]+", token):
            raise SetupError(f"Set {TOKEN_NAME} in GitHub Actions Secrets.")
        connect(token)
    except SetupError as error:
        print(f"::error::{error}")
        raise SystemExit(1) from None
    except urllib.error.HTTPError as error:
        print(f"::error::DiTable returned HTTP {error.code} while connecting the assignments base.")
        raise SystemExit(1) from None
    except Exception as error:
        print(f"::error::Assignments setup failed ({type(error).__name__}).")
        raise SystemExit(1) from None
