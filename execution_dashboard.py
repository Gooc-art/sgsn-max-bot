"""Read-only publication of the separate, explicitly admitted manager dashboard."""
from collections import Counter
from dataclasses import replace
from datetime import datetime
import os
import re
import sys
import time
import urllib.request

import assignment_reports
import assignments
import ditable
import okr_data
import okr_storage

VIEWERS = "execution/viewers.json"
BOARD = "execution/manager-dashboard.json"
POLICY_LIMIT = 16384
UID = re.compile(r"[1-9][0-9]{0,18}")
DELAY = 60


def enabled() -> bool:
    return os.environ.get("SGSN_ASSIGNMENTS_EXECUTION_ENABLED") == "1"


def eligible(staff, configured, admitted):
    counts = Counter(assignments.text(row, assignments.MAX_ID) for row in staff.values())
    return sorted(uid for uid in configured & admitted if UID.fullmatch(uid) and counts[uid] == 1)


def clean(value, size=384):
    # Plain text, length-bounded. No raw application records, credential fields or document URLs.
    return value.strip()[:size] if isinstance(value, str) else ""


def projection(viewer, tasks, units, overview, stamp):
    output = []
    for task in tasks:
        if task.draft:
            continue
        persons = {person.id: person for person in task.participants}
        people = [{"name": clean(person.name, 160), "unit": clean(person.unit, 160),
                   "role": clean(person.role, 50), "due": person.due, "status": clean(person.status, 50)}
                  for person in persons.values()]
        report_items = []
        for report in overview.visible_reports(task.id):
            person = persons.get(report.participant_id)
            report_items.append({"kind": clean(report.kind, 40), "scope": clean(report.scope, 50),
                "participant": clean(person.name, 160) if person else "", "review": report.status,
                "due": report.due, "submitted": report.submitted, "decided": report.decided})
        output.append({"title": clean(task.title, 220), "title_source": task.title_source,
                       "unit": clean(task.unit, 160),
                       "employee": clean(task.employee, 160), "state": task.state,
                       "progress": clean(task.progress, 80), "mode": task.mode, "issued": task.issued,
                       "due": task.due, "participants": people, "reports": report_items})
    return {"type":"execution", "checked_at": int(stamp.timestamp()),
            "updated_at": stamp.isoformat(timespec="seconds"), "today": stamp.date().isoformat(),
            "units": units, "tasks": output}


def organization_directory(units):
    """Include standalone, parent and nested divisions from the pinned base."""
    options = set()
    for value in units.values():
        parts = [piece.strip() for piece in value.split(" / ")]
        if not parts or any(not piece for piece in parts):
            continue
        for depth in range(1, len(parts) + 1):
            options.add(" / ".join(parts[:depth]))
    return sorted(options, key=lambda value: (value.casefold(), value))


def publish_once(admitted):
    if not enabled():
        return
    storage = okr_storage.configured_storage()
    token = assignments.configured_token()
    pinned = os.environ.get("SGSN_ASSIGNMENTS_EXPECTED_BASE_UUID", "").strip()
    allowed = okr_data.allowed_viewers(os.environ.get("SGSN_ASSIGNMENTS_EXECUTION_VIEWER_IDS", ""))
    if storage is None or storage.bucket != assignments.PRIVATE_BUCKET:
        raise ValueError("Protected snapshot storage is not configured")
    opener = urllib.request.build_opener(okr_data.NoRedirect())
    def put(key, value, limit):
        okr_storage.put_snapshot(replace(storage, object_key=key), value, limit, opener)
    def deny_all():
        put(VIEWERS, {"updated_at": int(time.time()), "max_user_ids": []}, POLICY_LIMIT)
    configured = set(allowed) & set(admitted())
    if not configured:
        deny_all()
        return
    if not token or not pinned or not assignments.groups_enabled():
        deny_all()
        raise ValueError("Assignments deployment settings are incomplete")
    client = ditable.Ditable(token)
    client.authenticate()
    if client.base_uuid != pinned:
        deny_all()
        raise ValueError("Wrong assigned base")
    staff = {row["_id"]: row for row in client.list_rows(assignments.EMPLOYEES)}
    audience = eligible(staff, configured, set(admitted()))
    if not audience:
        deny_all()
        return
    units = {row["_id"]: assignments.text(row, "Название") for row in client.list_rows(assignments.UNITS)}
    directory = organization_directory(units)
    if not directory:
        deny_all()
        raise ValueError("Organizational directory is empty")
    # This synthetic Viewer stays in the pure readers only; it cannot reach bot command handlers.
    viewer = assignments.Viewer("", "", False, True)
    tasks = assignments.read_assignments(client, viewer, staff, units, display_source_result=True)
    report_data = assignment_reports.read_overview(client, viewer, tasks)
    audience = eligible(staff, set(allowed), set(admitted()))
    if not audience:
        deny_all()
        return
    stamp = datetime.now(assignments.TIMEZONE)
    data = projection(viewer, tasks, directory, report_data, stamp)
    put(BOARD, data, okr_data.MAX_SNAPSHOT_BYTES)
    put(VIEWERS, {"updated_at":data["checked_at"], "max_user_ids":audience}, POLICY_LIMIT)


def publish_forever(admitted):
    while enabled():
        started = time.monotonic()
        try:
            publish_once(admitted)
        except Exception as error:
            print("Assignment dashboard refresh:", type(error).__name__, file=sys.stderr)
        time.sleep(max(5, DELAY - (time.monotonic() - started)))
