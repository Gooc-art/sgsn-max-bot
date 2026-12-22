"""Refresh derived DiTable assignment columns without publishing or assigning work."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import datetime

import assignments as a
import ditable


NUMBER = "№ поручения"
COMPLETION = "Исполнено участниками"
CHECK = "Контроль заполнения"
UNIT = "Подразделение"
DUE = "Общий срок"
FIELDS = {
    a.TASKS: {NUMBER: "text", COMPLETION: "text", CHECK: "text"},
    a.PARTICIPANTS: {UNIT: "text", DUE: "date", CHECK: "text"},
}


def _reporter_target(client: ditable.Ditable) -> str:
    tables = client.base_request("GET", "/metadata/")["metadata"]["tables"]
    by_name = {table["name"]: table for table in tables}
    for name, fields in FIELDS.items():
        existing = {column["name"]: column["type"] for column in by_name[name]["columns"]}
        if not fields.items() <= existing.items():
            raise ValueError("Проверьте поля контроля заполнения в ДИТейбле.")
    reporter, = (c for c in by_name[a.TASKS]["columns"] if c["name"] == a.REPORTER)
    target, = (name for name in (a.EMPLOYEES, a.PARTICIPANTS)
               if by_name[name]["_id"] == reporter["data"]["other_table_id"])
    return target


def _rows(client: ditable.Ditable, name: str) -> dict[str, dict]:
    result = {}
    for row in client.list_rows(name):
        key = row.get("_id")
        if not isinstance(key, str) or not a.ROW_ID.fullmatch(key) or key in result:
            raise ValueError("Не удалось однозначно определить строку в ДИТейбле.")
        result[key] = row
    return result


def _created_day(row: dict) -> str:
    value = row.get("_ctime")
    if not isinstance(value, str):
        return ""
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if stamp.tzinfo:
            stamp = stamp.astimezone(a.TIMEZONE)
        return stamp.date().isoformat()
    except (ValueError, OverflowError):
        return ""


def _label(row: dict, task: dict, name: str, number: str) -> str:
    role = a.text(row, "Роль")
    if not name or role not in a.ROLES or not number:
        return ""
    title = a.text(task, "Поручение")
    previous = {"", title, f"{name} — {title}"}
    for known in a.ROLES:
        previous.update((f"{name} — {known}", f"{name} · {known} · № {number}"))
    if row.get("Назначение") is None or a.text(row, "Назначение") in previous:
        return f"{name} · {role} · № {number}"
    return ""


def _employee_issues(employee: dict, ids: Counter) -> list[str]:
    if not employee:
        return ["Нет связи с сотрудником"]
    issues = []
    if not a.text(employee, "ФИО"):
        issues.append("Нет ФИО")
    uid = a.text(employee, a.MAX_ID)
    if not re.fullmatch(r"[1-9][0-9]{0,18}", uid):
        issues.append("Не привязан MAX ID")
    elif ids[uid] != 1:
        issues.append("MAX ID повторяется")
    return issues


def _check(issues: list[str], draft: bool = False) -> str:
    parts = ["Черновик"] if draft else []
    parts.extend(dict.fromkeys(issues))
    return " · ".join(parts) or "Заполнено"


def _changes(row: dict, values: dict) -> dict:
    changes = {}
    for key, value in values.items():
        current = row.get(key)
        if key == DUE and isinstance(current, str):
            current = current[:10]
        if (current or "") != value:
            changes[key] = value
    return changes


def _write(client: ditable.Ditable, table: str, original: dict, changes: dict) -> None:
    if not changes:
        return
    # DiTable has no conditional update. Recheck before writing and verify
    # the result before using new task numbers in participant labels.
    if _rows(client, table) != original:
        raise ValueError("Данные изменились во время заполнения.")
    client.update_rows(table, [{"row_id": key, "row": values} for key, values in changes.items()])
    saved = _rows(client, table)
    if any(key not in saved or _changes(saved[key], values) for key, values in changes.items()):
        raise RuntimeError("ДИТейбл не подтвердил заполнение полей.")


def refresh(client: ditable.Ditable) -> dict[str, int]:
    """Recompute display fields and backfill only unambiguous empty source cells."""
    with a.UPDATE_LOCK:
        return _refresh(client)


def _refresh(client: ditable.Ditable) -> dict[str, int]:
    target = _reporter_target(client)
    units = _rows(client, a.UNITS)
    staff = _rows(client, a.EMPLOYEES)
    max_ids = defaultdict(list)
    for employee_id, employee in staff.items():
        max_ids[a.text(employee, a.MAX_ID)].append(employee_id)
    ids = Counter({uid: len(matches) for uid, matches in max_ids.items()})
    tasks = _rows(client, a.TASKS)
    participants = _rows(client, a.PARTICIPANTS)
    reports = _rows(client, a.REPORTS)
    reported_tasks = {a.one_link(row.get("Поручение")) for row in reports.values()}
    reported_people = {a.one_link(row.get("Участник")) for row in reports.values()}
    people = defaultdict(list)
    for person in participants.values():
        if a.text(person, a.EXCLUDED) != a.YES:
            people[a.one_link(person.get("Поручение"))].append(person)

    numbers = Counter(a.text(task, NUMBER) for task in tasks.values())
    used = {value.lstrip("0") for value in numbers if value.isdecimal()}
    next_number = 1
    task_changes, participant_changes = {}, {}
    task_issues = participant_issues = 0
    for task_id, task in tasks.items():
        values = {}
        issues = []
        number = a.text(task, NUMBER)
        if task.get(NUMBER) in ("", None):
            while str(next_number) in used:
                next_number += 1
            number = values[NUMBER] = f"{next_number:03d}"
            next_number += 1
        elif numbers[number] > 1:
            issues.append("Номер повторяется")
        if task.get("Дата постановки") in ("", None) and (issued := _created_day(task)):
            values["Дата постановки"] = issued
        if not a.text(task, "Поручение"):
            issues.append("Нет названия")
        due = a.iso_day(task, "Срок исполнения")
        if not due:
            issues.append("Нет общего срока")
        interim = a.iso_day(task, "Срок промежуточного отчёта")
        if interim and due and interim > due:
            issues.append("Промежуточный срок позже общего")
        draft = task.get(a.PUBLICATION) in ("", None)
        rows = people.pop(task_id, [])
        counts = Counter(a.one_link(row.get("Сотрудник")) for row in rows)
        managed, wanted, conflict = a.direct_roster(task)
        if conflict:
            issues.append("Проверьте повторяющиеся роли и связи")
        members = {}
        done = 0
        reporters = set()
        for person in rows:
            key = person["_id"]
            employee_id = a.one_link(person.get("Сотрудник"))
            employee = staff.get(employee_id, {})
            role = a.text(person, "Роль")
            errors = _employee_issues(employee, ids)
            unit = units.get(a.one_link(employee.get("Управление")), {})
            unit_name = a.text(unit, "Название")
            if employee and not unit_name:
                errors.append("Нет подразделения")
            if role not in a.ROLES:
                errors.append("Не указана роль")
            if employee and counts[employee_id] > 1:
                errors.append("Участник указан несколько раз")
            if managed and wanted.get(employee_id) != role:
                errors.append("Роль не совпадает с поручением")
            personal = a.iso_day(person, "Срок участника")
            if personal and due and personal > due:
                errors.append("Срок участника позже общего")
            linked = employee and counts[employee_id] == 1 and role in a.ROLES
            if linked:
                members[employee_id] = role
                reporters.add(key if target == a.PARTICIPANTS else employee_id)
                done += int(a.text(person, a.PARTICIPANT_STATUS) == a.DONE)
            updates = {CHECK: _check(errors), DUE: due, UNIT: unit_name}
            if label := _label(person, task, a.text(employee, "ФИО"), number):
                updates["Назначение"] = label
            if (linked and draft and a.text(task, "Состояние") == a.ACTIVE
                    and person.get(a.PARTICIPANT_STATUS) in ("", None)
                    and task_id not in reported_tasks and key not in reported_people):
                updates[a.PARTICIPANT_STATUS] = a.ACTIVE
            if changes := _changes(person, updates):
                participant_changes[key] = changes
            participant_issues += bool(errors)
            issues.extend(errors)

        if managed and wanted != members:
            issues.append("Проверьте состав участников")
        legacy = a.one_link(task.get("Исполнитель")) if not (managed or rows or task.get(a.REPORT_MODE)) else ""
        if legacy:
            issues.extend(_employee_issues(staff.get(legacy, {}), ids))
        elif not members:
            issues.append("Нет участников")
        elif a.text(task, a.REPORT_MODE) != a.SHARED and set(members.values()) == {a.COEXECUTOR}:
            issues.append("Нет исполнителя или ответственного")
        if a.text(task, a.REPORT_MODE) == a.SHARED:
            if a.one_link(task.get(a.REPORTER)) not in reporters:
                issues.append("Выберите сдающего общий отчёт из состава")
        elif task.get(a.REPORTER):
            issues.append("Лишний сдающий общего отчёта")
        reviewer, reviewer_invalid = a.resolve_reviewer(task, staff, max_ids, set(members) | set(wanted) | {legacy})
        if reviewer_invalid:
            issues.append("Проверьте ссылку и права проверяющего")
        elif not reviewer and len({a.one_link(staff[key].get("Управление")) for key in members}) > 1:
            issues.append("Назначьте проверяющего для разных подразделений")
        values[COMPLETION] = f"{done} из {len(members)}"
        values[CHECK] = _check(issues, draft)
        if changes := _changes(task, values):
            task_changes[task_id] = changes
        task_issues += bool(issues)

    for rows in people.values():
        for person in rows:
            errors = ["Нет связи с поручением"]
            errors.extend(_employee_issues(staff.get(a.one_link(person.get("Сотрудник")), {}), ids))
            if changes := _changes(person, {CHECK: _check(errors)}):
                participant_changes[person["_id"]] = changes
            participant_issues += 1

    _write(client, a.TASKS, tasks, task_changes)
    _write(client, a.PARTICIPANTS, participants, participant_changes)
    return {
        "tasks_updated": len(task_changes), "participants_updated": len(participant_changes),
        "tasks_with_issues": task_issues, "participants_with_issues": participant_issues,
        "numbers_assigned": sum(NUMBER in values for values in task_changes.values()),
        "dates_filled": sum("Дата постановки" in values for values in task_changes.values()),
        "statuses_filled": sum(a.PARTICIPANT_STATUS in values for values in participant_changes.values()),
    }
