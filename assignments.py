"""DiTable assignments, employee access and private MAX dashboard data."""

from __future__ import annotations

import base64
import hmac
import hashlib
import json
import os
import re
import threading
import urllib.request
from collections import defaultdict
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime
from zoneinfo import ZoneInfo

import ditable
import employee_registry
import okr_data
import okr_storage

UNITS = "Управления"
EMPLOYEES = "Сотрудники"
TASKS = "Поручения"
REPORTS = "Отчёты"
PARTICIPANTS = "Участники поручений"
REPORT_MODE = "Порядок сдачи"
REPORTER = "Кто сдаёт общий отчёт"
PUBLICATION = "Рассылка в MAX"
PUBLISHED = "Опубликовать"
REVIEWER = "MAX ID проверяющего"
AUTHOR = "MAX ID постановщика"
REVIEWER_LINK = "Кто проверяет"
AUTHOR_LINK = "Кто поставил"
FULL_TEXT = "Полный текст поручения"
TASK_NUMBER = "№ поручения"
INDIVIDUAL = "Каждый за свою часть"
SHARED = "Один отчёт на всех"
COEXECUTOR = "Соисполнитель"
ROLES = {"Ответственный", "Исполнитель", COEXECUTOR}
DIRECT_ROLES = {
    "Исполнители": "Исполнитель", "Соисполнители": COEXECUTOR, "Ответственные": "Ответственный",
}
DIRECT_SYNC = "Состав синхронизирован"
DIRECT_MIGRATING = "Перенос"
EXCLUDED = "Исключён из состава"
YES = "Да"
PARTICIPANT_STATUS = "Статус участника"
PARTICIPANT_COMMENT = "Комментарий участника"
DONE = "Выполнено"
INTERIM = "Промежуточный"
FINAL = "Итоговый"
WAITING = "Ожидается"
PENDING = "На проверке"
REVISION = "На доработке"
ACCEPTED = "Принят"
ACTIVE = "В работе"
CLOSED = "Закрыто"
CANCELLED = "Отменено"
READY = "Готово к проверке"
PROGRESS = "Ход исполнения"
COMMENT = "Комментарий исполнителя"
MAX_ID = "Идентификатор МАКС"
COMMENT_LIMIT = 1500
TIMEZONE = ZoneInfo("Asia/Yekaterinburg")
ROW_ID = re.compile(r"[A-Za-z0-9_-]{1,48}")
PRIVATE_BUCKET = "sgsnsudservice-data"
LAUNCH_PREFIX = "assign_"
UPDATE_LOCK = threading.Lock()
ASSIGNED_REVIEWERS = okr_data.STATE_DIR / "assignment-reviewers.json"


@dataclass(frozen=True)
class Participant:
    id: str
    employee_id: str
    name: str
    unit: str
    role: str
    due: str
    status: str
    responsibility: str
    comment: str


@dataclass(frozen=True)
class Assignment:
    id: str
    title: str
    employee_id: str
    employee: str
    unit: str
    issued: str
    due: str
    expected: str
    state: str
    progress: str
    comment: str
    participants: tuple[Participant, ...] = ()
    mode: str = ""
    reporter: str = ""
    participant_conflict: bool = False
    title_source: str = "title"
    published: bool = False
    reviewer: str = ""
    reviewer_invalid: bool = False
    author: str = ""
    former_participants: tuple[Participant, ...] = ()
    full_text: str = ""
    author_invalid: bool = False
    card_schema: bool = False
    interim_due: str = ""

    @property
    def draft(self) -> bool:
        return self.card_schema and not self.published

    def participant(self, employee_id: str) -> Participant | None:
        return next((person for person in self.participants if person.employee_id == employee_id), None)

    def required_participants(self) -> tuple[Participant, ...]:
        return tuple(person for person in self.participants if person.role in ROLES - {COEXECUTOR})

    def overdue(self, today: date) -> bool:
        return self.state == ACTIVE and bool(self.due) and self.due < today.isoformat()


@dataclass(frozen=True)
class Viewer:
    employee_id: str
    unit: str
    manager: bool
    service_manager: bool
    name: str = ""
    secretary: bool = False
    assigned_reviewer: bool = False

    def can_view(self, task: Assignment) -> bool:
        return (self.can_edit(task) or self.service_manager or self.can_publish(task)
                or self.can_review(task) or self.is_closed_task_author(task))

    def is_closed_task_author(self, task: Assignment) -> bool:
        return bool(self.employee_id and task.author == self.employee_id and not task.author_invalid
                    and task.published and task.state == CLOSED)

    def can_publish(self, task: Assignment) -> bool:
        if (self.manager or self.service_manager) and self.can_review(task):
            return True
        if task.author != self.employee_id:
            return False
        if self.secretary or self.service_manager:
            return True
        if task.participants:
            return all(self.can_manage(person.unit, person.employee_id) for person in task.participants)
        return self.can_manage(task.unit, task.employee_id)

    def can_review(self, task: Assignment) -> bool:
        if self._assigned(task):
            return False
        if task.reviewer_invalid:
            return False
        if task.reviewer:
            return self.service_manager or (
                (self.manager or self.assigned_reviewer) and self.employee_id == task.reviewer
            )
        people = (*task.participants, *task.former_participants)
        if people:
            return all(self.can_manage(person.unit, person.employee_id) for person in people)
        return self.can_manage(task.unit, task.employee_id)

    def can_manage(self, unit: str, employee_id: str) -> bool:
        if not employee_id or self.employee_id == employee_id:
            return False
        return self.service_manager or (
            self.manager and bool(self.unit)
            and (unit == self.unit or unit.startswith(self.unit + " / "))
        )

    def can_edit(self, task: Assignment) -> bool:
        return not task.draft and self._assigned(task)

    def _assigned(self, task: Assignment) -> bool:
        if task.participants:
            return task.participant(self.employee_id) is not None
        return task.employee_id == self.employee_id


def configured_token() -> str:
    return os.environ.get("SGSN_ASSIGNMENTS_DITABLE_API_TOKEN", "").strip()


def groups_enabled() -> bool:
    return os.environ.get("SGSN_ASSIGNMENTS_GROUPS_ENABLED") == "1"


def manager_roles(user_id: str) -> tuple[bool, bool]:
    return (
        user_id in okr_data.allowed_viewers(os.environ.get("SGSN_ASSIGNMENTS_MANAGER_IDS", "")),
        user_id in okr_data.allowed_viewers(os.environ.get("SGSN_ASSIGNMENTS_SERVICE_MANAGER_IDS", "")),
    )


def secretary_role(user_id: str) -> bool:
    return user_id in okr_data.allowed_viewers(os.environ.get("SGSN_ASSIGNMENTS_SECRETARY_IDS", ""))


def reviewer_fingerprint(name: str) -> str:
    return hashlib.sha256(employee_registry.name_key(" ".join(name.split())).encode()).hexdigest()


def is_assigned_reviewer(uid: str, name: str) -> bool:
    if not uid or not name:
        return False
    try:
        fingerprints = json.loads(ASSIGNED_REVIEWERS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(fingerprints, list) or reviewer_fingerprint(name) not in fingerprints:
        return False
    return any(user_id == uid and status == "Совпало по ФИО"
               and reviewer_fingerprint(registered_name) == reviewer_fingerprint(name)
               for registered_name, user_id, status in employee_registry.registered_rows()[1:])


def one_link(value: object) -> str:
    if not isinstance(value, list) or len(value) != 1:
        return ""
    link = value[0]
    row_id = link.get("row_id") if isinstance(link, dict) else link
    return row_id if isinstance(row_id, str) and ROW_ID.fullmatch(row_id) else ""


def direct_roster(row: dict) -> tuple[bool, dict[str, str], bool]:
    """Return whether the card controls membership, its unambiguous choices and any conflicts."""
    managed = text(row, DIRECT_SYNC) == YES
    roles = {}
    conflict = set()
    invalid = False
    for column, role in DIRECT_ROLES.items():
        value = row.get(column)
        if not value:
            continue
        managed = True
        if not isinstance(value, list):
            invalid = True
            continue
        for link in value:
            employee_id = one_link([link])
            if not employee_id:
                invalid = True
            elif employee_id in roles:
                conflict.add(employee_id)
            else:
                roles[employee_id] = role
    return managed, {employee_id: role for employee_id, role in roles.items() if employee_id not in conflict}, invalid or bool(conflict)


def text(row: dict, field: str) -> str:
    value = row.get(field)
    if isinstance(value, dict) and field in {
        FULL_TEXT, "Ожидаемый результат", COMMENT, "Результат", "Замечание", "Что сделать", PARTICIPANT_COMMENT,
    }:
        value = value.get("text")
    return value.strip() if isinstance(value, str) else ""


def _employee_reference(row: dict, link_field: str, id_field: str, staff: dict[str, dict],
                        by_max_id: dict[str, list[str]]) -> tuple[str, bool]:
    """Resolve an optional staff link or legacy ID. Conflicting references grant no rights."""
    links = row.get(link_field)
    if row.get(id_field) is not None and not isinstance(row[id_field], str):
        return "", True
    uid = text(row, id_field)
    if links not in (None, "", []):
        employee_id = one_link(links)
        if not employee_id or employee_id not in staff:
            return "", True
        linked_uid = text(staff[employee_id], MAX_ID)
        if uid and linked_uid != uid:
            return "", True
        uid = linked_uid
        if not uid and link_field == AUTHOR_LINK:
            # DiTable can record an author who does not yet have MAX access.
            return "", False
    elif not uid:
        return "", False
    matches = by_max_id.get(uid, [])
    if len(matches) != 1 or not re.fullmatch(r"[1-9][0-9]{0,18}", uid):
        return "", True
    return matches[0], False


def resolve_reviewer(row: dict, staff: dict[str, dict], by_max_id: dict[str, list[str]],
                     members: set[str]) -> tuple[str, bool]:
    reviewer, invalid = _employee_reference(row, REVIEWER_LINK, REVIEWER, staff, by_max_id)
    if reviewer:
        employee = staff[reviewer]
        uid = text(employee, MAX_ID)
        scoped = one_link(row.get(REVIEWER_LINK)) == reviewer and is_assigned_reviewer(uid, text(employee, "ФИО"))
        if reviewer in members or not (any(manager_roles(uid)) or scoped):
            return "", True
    return reviewer, invalid


def iso_day(row: dict, field: str) -> str:
    try:
        return date.fromisoformat(text(row, field)[:10]).isoformat()
    except ValueError:
        return ""


def load_directory(client: ditable.Ditable, user_id: str) -> tuple[Viewer, dict[str, dict], dict[str, str]]:
    staff = {row["_id"]: row for row in client.list_rows(EMPLOYEES)}
    identities = [row for row in staff.values() if text(row, MAX_ID) == user_id]
    if not re.fullmatch(r"[1-9][0-9]{0,18}", user_id) or len(identities) != 1:
        raise PermissionError("MAX ID must identify exactly one employee in the assignments base")
    units = {row["_id"]: text(row, "Название") for row in client.list_rows(UNITS)}
    return make_viewer(identities[0], units, user_id), staff, units


def make_viewer(employee: dict, units: dict[str, str], user_id: str) -> Viewer:
    return Viewer(
        employee["_id"], units.get(one_link(employee.get("Управление")), ""),
        *manager_roles(user_id), text(employee, "ФИО"), secretary_role(user_id),
        is_assigned_reviewer(user_id, text(employee, "ФИО")),
    )


def load(client: ditable.Ditable, user_id: str) -> tuple[Viewer, list[Assignment]]:
    viewer, staff, units = load_directory(client, user_id)
    return viewer, read_assignments(client, viewer, staff, units)


def read_assignments(client: ditable.Ditable, viewer: Viewer, staff: dict[str, dict], units: dict[str, str],
                     *, display_source_result: bool = False) -> list[Assignment]:
    tasks = load_tasks(client, staff, units, display_source_result=display_source_result and viewer.service_manager)
    return [task for task in tasks if viewer.can_view(task)]


def load_tasks(client: ditable.Ditable, staff: dict[str, dict], units: dict[str, str],
               *, display_source_result: bool = False) -> list[Assignment]:
    by_max_id = defaultdict(list)
    for employee_id, row in staff.items():
        if text(row, MAX_ID):
            by_max_id[text(row, MAX_ID)].append(employee_id)
    participants = defaultdict(dict)
    former = defaultdict(list)
    conflict = set()
    if groups_enabled():
        for row in client.list_rows(PARTICIPANTS):
            task_id = one_link(row.get("Поручение"))
            if not task_id:
                continue
            employee_id = one_link(row.get("Сотрудник"))
            role = text(row, "Роль")
            excluded = text(row, EXCLUDED) == YES
            if (employee_id not in staff or role not in ROLES or not excluded and employee_id in participants[task_id]
                    or not ROW_ID.fullmatch(row["_id"])):
                if not excluded:
                    conflict.add(task_id)
                continue
            owner = staff[employee_id]
            person = Participant(
                row["_id"], employee_id, text(owner, "ФИО"), units.get(one_link(owner.get("Управление")), ""),
                role, iso_day(row, "Срок участника"), text(row, PARTICIPANT_STATUS) or ACTIVE,
                text(row, "Что сделать"), text(row, PARTICIPANT_COMMENT),
            )
            if excluded:
                former[task_id].append(person)
            else:
                participants[task_id][employee_id] = person
    visible = []
    for row in client.list_rows(TASKS):
        row_id = row["_id"]
        employee_id = one_link(row.get("Исполнитель"))
        state = text(row, "Состояние")
        title = text(row, "Поручение")
        card, wanted, bad_links = (
            direct_roster(row) if groups_enabled() and text(row, DIRECT_SYNC) != DIRECT_MIGRATING else (False, {}, False)
        )
        current = participants[row_id]
        history = list(former[row_id])
        if card:
            history.extend(p for key, p in current.items() if key not in wanted)
            current = {key: p for key, p in current.items() if key in wanted}
        people = tuple(sorted(current.values(), key=lambda p: (p.name.casefold(), p.id)))
        mode = text(row, REPORT_MODE) if groups_enabled() else ""
        if card and not mode:
            mode = INDIVIDUAL
        pending = card and {key: person.role for key, person in current.items()} != wanted
        invalid = row_id in conflict or bad_links or pending or bool(people and mode not in {INDIVIDUAL, SHARED})
        if mode or people or row_id in conflict or card:
            employee_id = ""
        expected = text(row, "Ожидаемый результат")
        issued = iso_day(row, "Дата постановки")
        due = iso_day(row, "Срок исполнения")
        title_source = "title"
        routable = bool(people or employee_id in staff or mode or invalid)
        # Only the read-only service dashboard may display an existing,
        # assigned row by its source result when its title cell is empty.
        # This does not mutate DiTable or enable any assignment actions.
        if (not title and display_source_result
                and expected and (people or employee_id in staff)):
            title = expected
            title_source = "expected"
        if not ROW_ID.fullmatch(row_id) or not title or state not in {ACTIVE, CLOSED, CANCELLED} or not routable:
            continue
        owner = staff.get(employee_id, {})
        reporter = one_link(row.get(REPORTER))
        if os.environ.get("SGSN_ASSIGNMENTS_REPORTER_TARGET") == "participant":
            reporter = next((person.employee_id for person in people if person.id == reporter), "")
        reviewer, reviewer_invalid = resolve_reviewer(row, staff, by_max_id, set(current) | {employee_id})
        author, author_invalid = _employee_reference(row, AUTHOR_LINK, AUTHOR, staff, by_max_id)
        task = Assignment(
            row_id, title, employee_id, ", ".join(person.name for person in people) or text(owner, "ФИО"),
            (people[0].unit if people and all(person.unit == people[0].unit for person in people) else
             "Несколько подразделений" if people else units.get(one_link(owner.get("Управление")), "")),
            issued, due, expected,
            state, text(row, PROGRESS) or ACTIVE, text(row, COMMENT),
            people, mode, reporter, invalid, title_source,
            published=text(row, PUBLICATION) == PUBLISHED,
            reviewer=reviewer, reviewer_invalid=reviewer_invalid,
            author=author, author_invalid=author_invalid,
            former_participants=tuple(history),
            full_text=text(row, FULL_TEXT), card_schema=TASK_NUMBER in row or FULL_TEXT in row,
            interim_due=iso_day(row, "Срок промежуточного отчёта"),
        )
        visible.append(task)
    visible.sort(key=lambda task: (task.state != ACTIVE, task.due or date.max.isoformat(), task.title.casefold()))
    return visible


def publication_error(task: Assignment) -> str:
    if not task.due:
        return "Укажите срок исполнения."
    if task.participant_conflict:
        return "Уточните состав, роли и порядок сдачи."
    # Keep previously published legacy assignments eligible for deadline updates.
    if (task.card_schema or not task.published) and any(p.due > task.due for p in task.participants):
        return "Личный срок участника не может быть позже общего срока исполнения."
    if task.interim_due and task.interim_due > task.due:
        return "Срок промежуточного отчёта не может быть позже общего срока исполнения."
    if task.reviewer_invalid:
        return "Выберите одного проверяющего с правами руководителя и уникальным MAX ID вне состава исполнителей."
    if task.author_invalid:
        return "Проверьте поле «Кто поставил» и MAX ID постановщика."
    if task.mode == SHARED and not task.participant(task.reporter):
        return "Укажите, кто из участников сдаёт общий отчёт."
    if task.mode == INDIVIDUAL and not task.required_participants():
        return "Добавьте хотя бы одного исполнителя или ответственного."
    if not task.participants and not task.employee_id:
        return "Назначьте исполнителя."
    return ""


def sync_employee_ids(client: ditable.Ditable, registrations: list[list[str]], admitted: set[str]) -> int:
    matches = [(employee_registry.name_key(name), user_id) for name, user_id, status in registrations
               if status == "Совпало по ФИО" and user_id in admitted and re.fullmatch(r"[1-9][0-9]{0,18}", user_id)]
    if not matches:
        return 0
    assigned = set()
    by_name = defaultdict(list)
    with UPDATE_LOCK:
        for row in client.list_rows(EMPLOYEES):
            by_name[employee_registry.name_key(" ".join(text(row, "ФИО").split()))].append(row)
            if row.get(MAX_ID) is not None:
                assigned.add(str(row[MAX_ID]).strip())
        updates = []
        for key, user_id in matches:
            same_name = by_name.get(key, [])
            if len(same_name) != 1 or user_id in assigned:
                continue
            row = same_name[0]
            if row.get(MAX_ID) not in (None, "") or not ROW_ID.fullmatch(row["_id"]):
                continue
            updates.append({"row_id": row["_id"], "row": {MAX_ID: user_id}})
            assigned.add(user_id)
        if updates:
            client.update_rows(EMPLOYEES, updates)
    return len(updates)


def change(client: ditable.Ditable, user_id: str, task_id: str, field: str, value: str) -> Assignment:
    if not ((field == PROGRESS and value in {ACTIVE, READY})
            or (field == COMMENT and 0 < len(value) <= COMMENT_LIMIT)):
        raise ValueError("Invalid assignment change")
    with UPDATE_LOCK:
        viewer, tasks = load(client, user_id)
        task = next((row for row in tasks if row.id == task_id), None)
        if task is None or not viewer.can_edit(task) or task.state != ACTIVE:
            raise PermissionError("Only the assignee may update an active assignment")
        if task.participants:
            if field != COMMENT or task.participant_conflict:
                raise PermissionError
            person = task.participant(viewer.employee_id)
            client.update_rows(PARTICIPANTS, [{"row_id": person.id, "row": {PARTICIPANT_COMMENT: value}}])
            return task
        attribute = "progress" if field == PROGRESS else "comment"
        if value != getattr(task, attribute):
            client.update_rows(TASKS, [{"row_id": task.id, "row": {field: value}}])
        return replace(task, **{attribute: value})


def format_day(day: str) -> str:
    return date.fromisoformat(day).strftime("%d.%m.%Y") if day else "не указан"


def dashboard_ready() -> bool:
    storage = okr_storage.configured_storage()
    return (os.environ.get("SGSN_ASSIGNMENTS_DASHBOARD_ENABLED") == "1"
            and storage is not None and storage.bucket == PRIVATE_BUCKET
            and bool(okr_data.mini_app_username()))


def dashboard_launch(user_id: str, bot_token: str, tasks: list[Assignment]) -> str:
    storage = okr_storage.configured_storage()
    if storage is None or storage.bucket != PRIVATE_BUCKET or not bot_token:
        raise ValueError("The private assignments dashboard is not configured")
    alias = hmac.digest(bot_token.encode(), f"assignments-dashboard:{user_id}".encode(), "sha256").hex()[:20]
    storage = replace(storage, object_key=f"assignments/{alias}.json")
    compact = f"{alias}?{okr_storage.signed_read_query(storage)}"
    launch = LAUNCH_PREFIX + base64.urlsafe_b64encode(compact.encode()).decode().rstrip("=")
    if len(launch) > 512:
        raise ValueError("The assignments launch parameter is too long")
    stamp = datetime.now(TIMEZONE)
    rows = []
    for task in tasks:
        if task.draft:
            continue
        row = asdict(task)
        row.pop("employee_id")
        row.pop("id")
        row.pop("reporter")
        row.pop("participant_conflict")
        row.pop("reviewer")
        row.pop("reviewer_invalid")
        row.pop("author")
        row.pop("author_invalid")
        row.pop("card_schema")
        row.pop("full_text")
        row.pop("former_participants")
        row.pop("published")
        row["participants"] = [{key: person[key] for key in ("name", "unit", "role", "due", "status")}
                               for person in row["participants"]]
        rows.append(row)
    okr_storage.put_snapshot(storage, {
        "type": "assignments", "updated_at": stamp.isoformat(timespec="seconds"),
        "today": stamp.date().isoformat(), "tasks": rows,
    }, okr_data.MAX_SNAPSHOT_BYTES, urllib.request.build_opener(okr_data.NoRedirect()))
    return launch
