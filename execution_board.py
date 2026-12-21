"""Read-only management projection for the signed MAX mini-app entry."""
from __future__ import annotations

import os
import re
import sys
import time
import urllib.request
from collections import Counter, defaultdict
from dataclasses import replace
from datetime import datetime
from uuid import UUID

import assignments as a
import ditable
import okr_data
import okr_storage

OBJECT = "execution/manager-dashboard.json"
REPORTS = "Отчёты"
INTERVAL = 60
MAX_AGE = 150
KINDS = {"Промежуточный", "Итоговый"}
REVIEWS = {"Ожидается", "На проверке", "На доработке", "Принят"}


def field(row, key):
    value = row.get(key)
    if isinstance(value, dict):
        value = value.get("text")
    return value.strip() if isinstance(value, str) else ""


def exact_uid(uid):
    return bool(re.fullmatch(r"[1-9][0-9]{0,18}", uid))


def project(client, configured_managers, admitted, now=None):
    now = now or datetime.now(a.TIMEZONE)
    staff = {row["_id"]: row for row in client.list_rows(a.EMPLOYEES)}
    ids = Counter(field(row, "Идентификатор МАКС") for row in staff.values())
    viewers = sorted(uid for uid in configured_managers & admitted
                     if exact_uid(uid) and ids[uid] == 1)
    if not viewers:
        # Intentionally publish an empty audience on revocation; no task data.
        return envelope(now, [], [], [])
    unit_rows = client.list_rows(a.UNITS)
    units = {row["_id"]: field(row, "Название") for row in unit_rows}
    tasks = {}
    for row in client.list_rows(a.TASKS):
        title = field(row, "Поручение")
        if not title:
            continue
        row_id = row["_id"]
        state = field(row, "Состояние")
        if not a.ROW_ID.fullmatch(row_id) or row_id in tasks or state not in {a.ACTIVE, a.CLOSED, a.CANCELLED}:
            raise ValueError("Invalid assignment status or identifier")
        owner = staff.get(a.one_link(row.get("Исполнитель")), {})
        tasks[row_id] = {
            "id": row_id, "title": title, "unit": units.get(a.one_link(owner.get("Управление")), ""),
            "employee": field(owner, "ФИО"), "issued": a.iso_day(row, "Дата постановки"),
            "due": a.iso_day(row, "Срок исполнения"), "expected": field(row, "Ожидаемый результат"),
            "state": state, "progress": field(row, a.PROGRESS) or a.ACTIVE,
            "comment": field(row, a.COMMENT),
        }
    reports = defaultdict(list)
    for row in client.list_rows(REPORTS):
        assignment = a.one_link(row.get("Поручение"))
        kind = field(row, "Вид")
        due = a.iso_day(row, "Срок отчёта")
        submitted = a.iso_day(row, "Дата сдачи")
        result = field(row, "Результат")
        if not any((assignment, kind, due, submitted, result, field(row, "Название"))):
            continue
        review = field(row, "Проверка") or "Ожидается"
        if assignment not in tasks or kind not in KINDS or review not in REVIEWS:
            raise ValueError("Invalid report link, type or status")
        # No document links, attachments, roster entries or credentials in the projection.
        reports[assignment].append({
            "kind": kind, "due": due, "submitted": submitted, "result": result,
            "review": review, "decided": a.iso_day(row, "Дата решения"),
            "remark": field(row, "Замечание"),
        })
    for task in tasks.values():
        task["reports"] = sorted(reports[task["id"]], key=lambda r: (r["submitted"] or r["due"], r["decided"], r["kind"]))
    data = sorted(tasks.values(), key=lambda t: (t["state"] != a.ACTIVE, t["due"] or "9999-12-31", t["title"].casefold()))
    return envelope(now, viewers, sorted(set(units.values()) - {""}), data)


def envelope(now, viewers, units, tasks):
    return {
        "schema": 1, "checked_at": int(now.timestamp()), "viewers": viewers,
        "dashboard": {"type": "execution", "updated_at": now.isoformat(timespec="seconds"),
                      "today": now.date().isoformat(), "units": units, "tasks": tasks},
    }


def enabled():
    return os.environ.get("SGSN_ASSIGNMENTS_EXECUTION_ENABLED") == "1"


def publish_forever(admitted_provider):
    while True:
        try:
            storage = okr_storage.configured_storage()
            if storage is None or storage.bucket != a.PRIVATE_BUCKET:
                raise ValueError("Private storage required")
            expected = UUID(os.environ.get("SGSN_ASSIGNMENTS_EXPECTED_BASE_UUID", ""))
            managers = okr_data.allowed_viewers(os.environ.get("SGSN_ASSIGNMENTS_SERVICE_MANAGER_IDS", ""))
            token = a.configured_token()
            if not token:
                raise ValueError("Assignment base not configured")
            client = ditable.Ditable(token)
            client.authenticate()
            if UUID(client.base_uuid) != expected:
                raise ValueError("Wrong assignment base")
            published = project(client, managers, admitted_provider())
            okr_storage.put_snapshot(replace(storage, object_key=OBJECT), published, okr_data.MAX_SNAPSHOT_BYTES,
                                     urllib.request.build_opener(okr_data.NoRedirect()))
        except Exception as error:
            print(f"Execution projection unavailable: {type(error).__name__}", file=sys.stderr)
        time.sleep(INTERVAL)
