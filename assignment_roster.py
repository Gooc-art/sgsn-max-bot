"""Synchronize DiTable participant records from the editable roster on the task card."""

from __future__ import annotations

from collections import defaultdict
import sys
import traceback
from urllib.error import HTTPError

import assignments as a
import ditable


def _fields(client: ditable.Ditable) -> dict[str, dict[str, dict]]:
    metadata = client.base_request("GET", "/metadata/")["metadata"]["tables"]
    return {t["name"]: {c["name"]: c for c in t["columns"]} for t in metadata}


def _get_task(client: ditable.Ditable, task_id: str, keys: dict[str, dict]) -> dict:
    row = client._read_row(a.TASKS, task_id)
    return {**row, **{name: ditable._cell(row, column) for name, column in keys.items()}}


def _unchanged(client: ditable.Ditable, task_id: str, keys: dict[str, dict], expected) -> dict:
    row = _get_task(client, task_id, keys)
    if a.direct_roster(row) != expected or a.text(row, a.DIRECT_SYNC) == a.DIRECT_MIGRATING:
        raise ValueError("The assignment composition changed during synchronization")
    return row


def _backfill(client: ditable.Ditable, task: dict, people: list[dict], staff: dict[str, dict],
              keys: dict[str, dict]) -> bool:
    # Freeze old membership during a partially completed backfill. This can
    # resume safely after a timeout or restart.
    task_id = task["_id"]
    mapping = defaultdict(list)
    employees = set()
    for person in people:
        employee_id = a.one_link(person.get("Сотрудник"))
        role = a.text(person, "Роль")
        if employee_id not in staff or employee_id in employees or role not in a.ROLES:
            return False
        employees.add(employee_id)
        mapping[role].append(employee_id)
    if not employees:
        # Keep legacy report identities. Copying an old single assignee into
        # the card is useful only once the historical reports are migrated.
        return False

    current = _get_task(client, task_id, keys)
    started = a.text(current, a.DIRECT_SYNC)
    if started != a.DIRECT_MIGRATING:
        if a.direct_roster(current)[0] or started:
            return False
        client.update_rows(a.TASKS, [{"row_id": task_id, "row": {a.DIRECT_SYNC: a.DIRECT_MIGRATING}}])
        if a.text(_get_task(client, task_id, keys), a.DIRECT_SYNC) != a.DIRECT_MIGRATING:
            raise ditable.LinkedRowUncertain(task_id)

    for column, role in a.DIRECT_ROLES.items():
        if mapping[role]:
            client.add_staff_links_if_empty(a.TASKS, task_id, column, a.EMPLOYEES, mapping[role])

    current = _get_task(client, task_id, keys)
    _, actual, invalid = a.direct_roster(current)
    expected = {employee_id: role for role, ids in mapping.items() for employee_id in ids}
    if invalid or actual != expected or a.text(current, a.DIRECT_SYNC) != a.DIRECT_MIGRATING:
        raise ditable.LinkedRowUncertain(task_id)
    client.update_rows(a.TASKS, [{"row_id": task_id, "row": {a.DIRECT_SYNC: a.YES}}])
    if a.text(_get_task(client, task_id, keys), a.DIRECT_SYNC) != a.YES:
        raise ditable.LinkedRowUncertain(task_id)
    return True


def _apply(client: ditable.Ditable, task: dict, people: list[dict], staff: dict[str, dict],
           keys: dict[str, dict]) -> int:
    task_id = task["_id"]
    signature = a.direct_roster(task)
    _, wanted, invalid = signature
    if invalid or not wanted.keys() <= staff.keys():
        return 0
    by_employee = defaultdict(list)
    unmatched = []
    for row in people:
        employee_id = a.one_link(row.get("Сотрудник"))
        if employee_id:
            by_employee[employee_id].append(row)
        elif a.text(row, a.EXCLUDED) != a.YES:
            unmatched.append(row)

    chosen = {}
    for employee_id in wanted:
        existing = by_employee[employee_id]
        usable = [row for row in existing if a.text(row, a.EXCLUDED) != a.YES]
        if len(usable) > 1 or not usable and len(existing) > 1:
            return 0
        chosen[employee_id] = (usable or existing or [None])[0]

    changes = [{"row_id": row["_id"], "row": {a.EXCLUDED: a.YES}} for row in unmatched]
    additions = []
    for employee_id, role in wanted.items():
        row = chosen[employee_id]
        if row is None:
            additions.append((employee_id, role))
            continue
        values = {}
        if a.text(row, a.EXCLUDED) == a.YES:
            values[a.EXCLUDED] = ""
        if a.text(row, "Роль") != role:
            values["Роль"] = role
        if values:
            changes.append({"row_id": row["_id"], "row": values})
    for employee_id, existing in by_employee.items():
        if employee_id not in wanted:
            for row in existing:
                if a.text(row, a.EXCLUDED) != a.YES:
                    changes.append({"row_id": row["_id"], "row": {a.EXCLUDED: a.YES}})

    mark = a.text(task, a.DIRECT_SYNC) != a.YES
    publish = (a.text(task, a.PUBLICATION) == a.PUBLISHED and a.text(task, "Поручение")
               and a.iso_day(task, "Срок исполнения") and any(role != a.COEXECUTOR for role in wanted.values()))
    defaults = {}
    if publish and not a.text(task, a.REPORT_MODE):
        defaults[a.REPORT_MODE] = a.INDIVIDUAL
    if publish and not a.text(task, "Состояние"):
        defaults["Состояние"] = a.ACTIVE
    if not (mark or changes or additions or defaults):
        return 0
    _unchanged(client, task_id, keys, signature)
    # Mark early so clearing all the selected people never reactivates a
    # legacy assignee after a partially completed write.
    if mark:
        client.update_rows(a.TASKS, [{"row_id": task_id, "row": {a.DIRECT_SYNC: a.YES}}])
    for employee_id, role in additions:
        _unchanged(client, task_id, keys, signature)
        name = a.text(staff[employee_id], "ФИО")
        client.append_linked_row(a.PARTICIPANTS, {
            "Назначение": f"{name} — {role}", "Роль": role, a.PARTICIPANT_STATUS: a.ACTIVE,
        }, "Поручение", a.TASKS, task_id, additional_links=(("Сотрудник", a.EMPLOYEES, employee_id),))
    if changes:
        _unchanged(client, task_id, keys, signature)
        client.update_rows(a.PARTICIPANTS, changes)
    if defaults:
        latest = _unchanged(client, task_id, keys, signature)
        if (a.text(latest, a.PUBLICATION) == a.PUBLISHED and a.text(latest, "Поручение")
                and a.iso_day(latest, "Срок исполнения")):
            updates = {name: value for name, value in defaults.items() if not a.text(latest, name)}
            if updates:
                client.update_rows(a.TASKS, [{"row_id": task_id, "row": updates}])
    return int(mark) + len(changes) + len(additions) + len(defaults)


def synchronize(client: ditable.Ditable) -> tuple[int, int]:
    """Return counts of changed tasks and tasks blocked by a conflicting edit."""
    if not a.groups_enabled():
        return 0, 0
    fields = _fields(client)
    keys = fields.get(a.TASKS, {})
    if not {*a.DIRECT_ROLES, a.DIRECT_SYNC} <= keys.keys() or a.EXCLUDED not in fields.get(a.PARTICIPANTS, {}):
        return 0, 0
    updated = blocked = 0
    with a.UPDATE_LOCK:
        staff = {row["_id"]: row for row in client.list_rows(a.EMPLOYEES)}
        by_task = defaultdict(list)
        for row in client.list_rows(a.PARTICIPANTS):
            if task_id := a.one_link(row.get("Поручение")):
                by_task[task_id].append(row)
        for task in client.list_rows(a.TASKS):
            task_id = task["_id"]
            if not isinstance(task_id, str) or not a.ROW_ID.fullmatch(task_id):
                continue
            if a.text(task, "Состояние") in {a.CLOSED, a.CANCELLED}:
                continue
            managed, _, invalid = a.direct_roster(task)
            if invalid:
                blocked += 1
                continue
            try:
                if a.text(task, a.DIRECT_SYNC) == a.DIRECT_MIGRATING or not managed:
                    people = [row for row in by_task[task_id] if a.text(row, a.EXCLUDED) != a.YES]
                    updated += int(_backfill(client, task, people, staff, keys))
                else:
                    updated += int(bool(_apply(client, task, by_task[task_id], staff, keys)))
            except (ValueError, ditable.LinkedRowUncertain, HTTPError) as error:
                blocked += 1
                cause = error.__cause__ or error
                frames = traceback.extract_tb(cause.__traceback__)
                stages = [f"{frame.name}:{frame.lineno}" for frame in frames
                          if frame.filename.endswith(("/ditable.py", "/assignment_roster.py"))]
                status = f" HTTP {cause.code}" if isinstance(cause, HTTPError) else ""
                print(f"Assignments roster blocked: {type(cause).__name__}{status} "
                      + "/".join(stages), file=sys.stderr)
    return updated, blocked
