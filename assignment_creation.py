"""Private MAX conversation for managers issuing assignments in DiTable."""

from __future__ import annotations

import os
import re
import secrets
import sys
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta

import assignments
import ditable


START = "assignments:new"
INPUT = START + ":input"
PAGE_SIZE = 6
TITLE_LIMIT = 200
RESULT_LIMIT = 1500
CANCEL = [("Отмена", "assignment_control")]
NAV = [("← Назад", START + ":back"), *CANCEL]
TASK_LIST = [("Поручения", "assignments")]
ROLE_OPTIONS = {"responsible": "Ответственный", "executor": "Исполнитель", "coexecutor": assignments.COEXECUTOR}
TEAM_LIMIT = 12


@dataclass(frozen=True)
class Employee:
    id: str
    name: str
    unit: str

    @property
    def label(self) -> str:
        return f"{self.name} · {self.unit}" if self.unit else self.name


@dataclass
class Draft:
    user_id: str
    manager_id: str
    step: str = "choose"
    query: str = ""
    employee: Employee | None = None
    title: str = ""
    due: date | None = None
    expected: str = ""
    interim: date | None = None
    confirmation: str = ""
    group: bool = False
    team: tuple[tuple[Employee, str], ...] = ()
    mode: str = ""
    reporter: str = ""
    reviewer: str = ""
    reviewer_name: str = ""


Response = tuple[str, list[list[tuple[str, str]]], Draft | None]


def _today() -> date:
    return datetime.now(assignments.TIMEZONE).date()


def _date(value: str) -> date | None:
    for pattern in ("%d.%m.%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, pattern).date()
        except ValueError:
            pass
    return None


def _employees(client: ditable.Ditable, user_id: str, draft: Draft | None) -> tuple[str, dict[str, Employee]]:
    viewer, staff, units = assignments.load_directory(client, user_id)
    if not (viewer.service_manager or viewer.manager or viewer.secretary and assignments.groups_enabled()
            ) or (draft and viewer.employee_id != draft.manager_id):
        raise PermissionError("Only a configured manager can issue an assignment")
    available = {}
    for row_id, row in staff.items():
        unit = units.get(assignments.one_link(row.get("Управление")), "")
        name = assignments.text(row, "ФИО")
        if (name and isinstance(row_id, str) and assignments.ROW_ID.fullmatch(row_id)
                and (viewer.can_manage(unit, row_id) or viewer.secretary and row_id != viewer.employee_id)):
            available[row_id] = Employee(row_id, name, unit)
    return viewer.employee_id, available


def _search_key(value: str) -> str:
    return " ".join(value.casefold().replace("ё", "е").split())


def _choose(client: ditable.Ditable, user_id: str, draft: Draft | None, action: str, text: str) -> Response:
    manager_id, available = _employees(client, user_id, draft)
    if not available:
        return "Нет сотрудников, которым ты можешь дать поручение.", [CANCEL], None
    if draft is None:
        draft = Draft(user_id, manager_id, group=assignments.groups_enabled())
    if action.startswith(START + ":employee:"):
        employee = available.get(action.removeprefix(START + ":employee:"))
        if employee is None:
            raise PermissionError("Assignee outside manager scope")
        if draft.group:
            if len(draft.team) >= TEAM_LIMIT or any(person.id == employee.id for person, _ in draft.team):
                raise ValueError("Employee is already selected or the group is full")
            return _prompt(replace(draft, step="role", employee=employee))
        return _prompt(replace(draft, step="title", employee=employee))
    if action == INPUT or action == START + ":clear":
        draft = replace(draft, query=_search_key(text) if action == INPUT else "")
    matches = sorted(
        (person for person in available.values() if draft.query in _search_key(f"{person.name} {person.unit}")
         and all(p.id != person.id for p, _ in draft.team)),
        key=lambda person: (person.name.casefold(), person.unit, person.id),
    )
    last = max(0, (len(matches) - 1) // PAGE_SIZE)
    match = re.fullmatch(START + r":page:([0-9]{1,6})", action)
    page = min(int(match[1]), last) if match else 0
    message = "Выбери исполнителя" if matches else "Сотрудников по запросу не найдено"
    if last:
        message += f" · стр. {page + 1}/{last + 1}"
    message += ". Для поиска напиши фамилию или название управления."
    rows = [[(person.label[:95], f"{START}:employee:{person.id}")]
            for person in matches[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]]
    if last:
        rows.append([(label, f"{START}:page:{index}") for label, index in (("←", page - 1), ("→", page + 1))
                     if 0 <= index <= last])
    if draft.query:
        rows.append([("Все доступные сотрудники", START + ":clear")])
    if draft.team:
        message = f"Выбрано — {len(draft.team)}\n" + message
        rows.append([("Продолжить с выбранными", START + ":team_done")])
        rows.append([("Убрать последнего", START + ":undo")])
    return message, [*rows, CANCEL], draft


def _prompt(draft: Draft, notice: str = "") -> Response:
    rows = []
    if draft.step == "role":
        message = f"Выберите роль сотрудника {draft.employee.name}."
        rows.extend([[(label, f"{START}:role:{key}")] for key, label in ROLE_OPTIONS.items()])
    elif draft.step == "mode":
        message = "Как сотрудники будут сдавать итог?"
        rows.extend([[(assignments.INDIVIDUAL, START + ":individual")], [(assignments.SHARED, START + ":shared")]])
    elif draft.step == "reporter":
        message = "Кто из выбранных сотрудников сдаст общий отчёт?"
        rows.extend([[(person.name[:95], f"{START}:reporter:{person.id}")] for person, _ in draft.team])
    elif draft.step == "reviewer":
        message = "Напишите фамилию проверяющего. Можно указать известный MAX ID."
        if any(assignments.manager_roles(draft.user_id)):
            rows.append([("Я буду проверять", START + ":self_review")])
    elif draft.step == "title":
        message = (f"Участников — {len(draft.team)}.\n" if draft.group else f"Исполнитель — {draft.employee.label}.\n")
        message += f"Напишите название поручения до {TITLE_LIMIT} символов."
    elif draft.step == "due":
        message = "Укажи срок исполнения в формате ДД.ММ.ГГГГ, начиная с сегодняшнего дня."
    elif draft.step == "expected":
        message = f"Опиши ожидаемый результат одним сообщением до {RESULT_LIMIT} символов."
    elif draft.step == "interim":
        latest = draft.due - timedelta(days=1)
        message = ("Нужен промежуточный отчёт? Укажи дату в формате ДД.ММ.ГГГГ "
                   f"с сегодняшнего дня по {latest:%d.%m.%Y} включительно.")
        rows.append([("Без промежуточного отчёта", START + ":skip")])
    else:
        interim = draft.interim.strftime("%d.%m.%Y") if draft.interim else "не нужен"
        people = "\n".join(f"{person.name} — {role}" + (" · сдаёт общий отчёт" if draft.reporter == person.id else "")
                           for person, role in draft.team)
        names = people + "\n" + draft.mode if draft.group else "Исполнитель — " + draft.employee.label
        review_line = f"Проверяющий — {draft.reviewer_name}\n" if draft.group else ""
        message = (f"Проверь поручение\n\n{draft.title}\n{names}\n{review_line}"
                   f"Срок исполнения — {draft.due:%d.%m.%Y}\nПромежуточный отчёт — {interim}\n\n"
                   f"Ожидаемый результат\n{draft.expected}")
        rows.append([("📨 Опубликовать" if draft.group else "✅ Создать поручение",
                      f"{START}:confirm:{draft.confirmation}")])
    return (notice + "\n\n" if notice else "") + message, [*rows, NAV], draft


def _reviewers(client: ditable.Ditable, draft: Draft) -> dict[str, str]:
    candidates = {}
    seen = set()
    members = {person.id for person, _ in draft.team}
    for row in client.list_rows(assignments.EMPLOYEES):
        uid = assignments.text(row, assignments.MAX_ID)
        name = assignments.text(row, "ФИО")
        if uid in seen:
            candidates.pop(uid, None)
            continue
        seen.add(uid)
        if (row["_id"] not in members and name and re.fullmatch(r"[1-9][0-9]{0,18}", uid)
                and any(assignments.manager_roles(uid))):
            candidates[uid] = name
    return candidates


def _reviewer_prompt(client: ditable.Ditable, draft: Draft, query: str = "") -> Response:
    prompt, rows, draft = _prompt(draft)
    review_rows = [[(name[:95], f"{START}:reviewer:{uid}")]
                   for uid, name in sorted(_reviewers(client, draft).items(), key=lambda item: item[1].casefold())
                   if _search_key(query) in _search_key(name)]
    if query and not review_rows:
        prompt = "Проверяющий с таким именем не найден. " + prompt
    return prompt, [*review_rows[:6], *rows], draft


def _save_group(client: ditable.Ditable, draft: Draft, today: date) -> Response:
    a = assignments
    if _reviewers(client, draft).get(draft.reviewer) != draft.reviewer_name:
        return _reviewer_prompt(client, replace(draft, step="reviewer"))
    try:
        task_id = client.append_linked_row(a.TASKS, {
            "Поручение": draft.title, "Дата постановки": today.isoformat(), "Срок исполнения": draft.due.isoformat(),
            "Ожидаемый результат": draft.expected, a.REPORT_MODE: draft.mode,
            a.REVIEWER: draft.reviewer, a.AUTHOR: draft.user_id,
        }, "Исполнитель", a.EMPLOYEES, draft.team[0][0].id)
        participant_ids = {}
        for person, role in draft.team:
            participant_ids[person.id] = client.append_linked_row(a.PARTICIPANTS, {
                "Назначение": f"{person.name} — {draft.title}", "Роль": role, a.PARTICIPANT_STATUS: a.ACTIVE,
            }, "Поручение", a.TASKS, task_id, additional_links=(("Сотрудник", a.EMPLOYEES, person.id),))
        if draft.mode == a.SHARED:
            participant_link = os.environ.get("SGSN_ASSIGNMENTS_REPORTER_TARGET") == "participant"
            client.link_empty_cell(a.TASKS, task_id, a.REPORTER, a.PARTICIPANTS if participant_link else a.EMPLOYEES,
                                   participant_ids[draft.reporter] if participant_link else draft.reporter)
        if draft.interim:
            for person, role in draft.team:
                scope = ("Общий отчёт" if person.id == draft.reporter else "Материалы участника") if draft.mode == a.SHARED else (
                    "Материалы участника" if role == a.COEXECUTOR else "Личный отчёт")
                client.append_linked_row(a.REPORTS, {
                    "Название": f"Промежуточный отчёт — {draft.title}", "Вид": a.INTERIM,
                    "Срок отчёта": draft.interim.isoformat(), "Проверка": a.WAITING, "Что сдаётся": scope,
                }, "Поручение", a.TASKS, task_id, additional_links=(("Участник", a.PARTICIPANTS, participant_ids[person.id]),))
        # A partial setup stays outside the active list and cannot notify staff.
        client.update_rows(a.TASKS, [{"row_id": task_id, "row": {
            "Состояние": a.ACTIVE, a.PROGRESS: a.ACTIVE, a.PUBLICATION: a.PUBLISHED,
        }}])
        _, visible = a.load(client, draft.user_id)
        task = next((task for task in visible if task.id == task_id), None)
        if (not task or not task.published or a.publication_error(task)
                or {p.id for p in task.participants} != set(participant_ids.values())):
            raise ditable.LinkedRowUncertain(task_id)
    except Exception as error:
        print(f"Group assignment publication failed: {type(error).__name__}", file=sys.stderr)
        return "Публикация не подтверждена. Проверьте поручение в ДИТейбле перед повторной попыткой.", [TASK_LIST], None
    return "Поручение опубликовано. Уведомления в очереди.", [
        [("Открыть поручение", f"assignments:task:{task_id}")],
        [("Доставка в MAX", f"assignments:delivery:{task_id}")], TASK_LIST,
    ], None


def _save(client: ditable.Ditable, draft: Draft, action: str) -> Response:
    with assignments.UPDATE_LOCK:
        if not draft.confirmation:
            return "Подтверждение устарело. Проверь список поручений.", [TASK_LIST], None
        if action != f"{START}:confirm:{draft.confirmation}":
            return _prompt(draft, "Подтверждение устарело. Проверь текущий черновик.")
        # Consume this exact confirmation before any write, even on a timeout.
        draft.confirmation = ""
        _, available = _employees(client, draft.user_id, draft)
        employees = [person for person, _ in draft.team] if draft.group else [draft.employee]
        if not employees or any(not person or available.get(person.id) != person for person in employees):
            raise PermissionError("Assignee changed or no longer available")
        today = _today()
        if draft.due < today:
            return _prompt(replace(draft, step="due"), "Срок исполнения уже прошёл.")
        if draft.interim and not today <= draft.interim < draft.due:
            return _prompt(replace(draft, step="expected" if today == draft.due else "interim"),
                           "Срок промежуточного отчёта уже прошёл.")
        if draft.group:
            return _save_group(client, draft, today)
        try:
            task_id = client.append_linked_row(assignments.TASKS, {
                "Поручение": draft.title, "Дата постановки": today.isoformat(),
                "Срок исполнения": draft.due.isoformat(), "Ожидаемый результат": draft.expected,
                "Состояние": assignments.ACTIVE, assignments.PROGRESS: assignments.ACTIVE,
            }, "Исполнитель", assignments.EMPLOYEES, draft.employee.id)
        except ditable.LinkedRowUncertain:
            return ("Не удалось подтвердить создание поручения. Проверь ДИТейбл перед повторной попыткой.",
                    [TASK_LIST], None)
        except Exception as error:
            print(f"Assignment creation failed: {type(error).__name__}", file=sys.stderr)
            return "Не удалось создать поручение. Проверь список перед повторной попыткой.", [TASK_LIST], None
        message = "Поручение создано."
        if draft.interim:
            try:
                client.append_linked_row(assignments.REPORTS, {
                    "Название": f"Промежуточный отчёт — {draft.title}", "Вид": assignments.INTERIM,
                    "Срок отчёта": draft.interim.isoformat(), "Проверка": assignments.WAITING,
                }, "Поручение", assignments.TASKS, task_id)
                message += f" Промежуточный отчёт ожидается к {draft.interim:%d.%m.%Y}."
            except Exception as error:
                print(f"Interim report creation failed: {type(error).__name__}", file=sys.stderr)
                message += (" Не удалось подтвердить создание промежуточного отчёта. "
                            "Проверь таблицу «Отчёты» в ДИТейбле. Не создавай поручение повторно.")
        return message, [[("Открыть поручение", f"assignments:task:{task_id}")], TASK_LIST], None


def response(client: ditable.Ditable, user_id: str, action: str, text: str, draft: Draft | None) -> Response:
    if not (any(assignments.manager_roles(user_id)) or assignments.secretary_role(user_id) and assignments.groups_enabled()):
        raise PermissionError("Only a configured manager can issue an assignment")
    if action == START:
        return _choose(client, user_id, None, action, "")
    if draft is None:
        return "Черновик уже недоступен. Проверь список поручений.", [TASK_LIST], None
    if draft.user_id != user_id:
        raise PermissionError("Draft belongs to another manager")
    text = text.strip()
    if draft.step == "choose":
        if draft.group and action == START + ":undo":
            draft = replace(draft, team=draft.team[:-1])
        if draft.group and draft.team and action == START + ":team_done":
            return _prompt(replace(draft, step="mode"))
        return _choose(client, user_id, draft, action, text)
    if action == START + ":back":
        if draft.step == "mode" or draft.step == "role" or draft.step == "title" and not draft.group:
            return _choose(client, user_id, replace(draft, step="choose"), action, "")
        previous = {"due": "title", "expected": "due", "interim": "expected", "confirm": "interim",
                    "reporter": "mode", "reviewer": "mode", "title": "reviewer"}[draft.step]
        if previous == "interim" and draft.due <= _today():
            previous = "expected"
        return _prompt(replace(draft, step=previous, confirmation=""))
    if draft.step == "role":
        role = ROLE_OPTIONS.get(action.removeprefix(START + ":role:"))
        if role:
            return _choose(client, user_id, replace(draft, step="choose", query="",
                           team=(*draft.team, (draft.employee, role))), START + ":clear", "")
        return _prompt(draft)
    if draft.step == "mode":
        if action == START + ":individual":
            if all(role == assignments.COEXECUTOR for _, role in draft.team):
                return _prompt(draft, "Добавьте хотя бы одного исполнителя или ответственного.")
            return _reviewer_prompt(client, replace(draft, step="reviewer", mode=assignments.INDIVIDUAL, reporter=""))
        if action == START + ":shared":
            return _prompt(replace(draft, step="reporter", mode=assignments.SHARED))
        return _prompt(draft)
    if draft.step == "reporter":
        person_id = action.removeprefix(START + ":reporter:")
        if any(person.id == person_id for person, _ in draft.team):
            return _reviewer_prompt(client, replace(draft, step="reviewer", reporter=person_id))
        return _prompt(draft)
    if draft.step == "reviewer":
        if action == START + ":self_review":
            reviewer = user_id
        elif action.startswith(START + ":reviewer:"):
            reviewer = action.removeprefix(START + ":reviewer:")
        else:
            reviewer = text if action == INPUT else ""
        name = _reviewers(client, draft).get(reviewer)
        if name:
            return _prompt(replace(draft, step="title", reviewer=reviewer, reviewer_name=name))
        return _reviewer_prompt(client, draft, text if action == INPUT else "")
    if draft.step == "confirm":
        if action.startswith(START + ":confirm:"):
            return _save(client, draft, action)
        return _prompt(draft, "Подтверди поручение кнопкой.")
    skip = draft.step == "interim" and action == START + ":skip"
    if not skip and action != INPUT:
        return _prompt(draft)
    if draft.step == "title":
        if not text or len(text) > TITLE_LIMIT or len(text.splitlines()) != 1:
            return _prompt(draft, "Нужно название в одну строку.")
        return _prompt(replace(draft, step="due", title=text))
    if draft.step == "due":
        due = _date(text)
        if not due or due < _today():
            return _prompt(draft, "Проверь дату.")
        return _prompt(replace(draft, step="expected", due=due))
    if draft.step == "expected":
        if not text or len(text) > RESULT_LIMIT:
            return _prompt(draft, "Нужно краткое описание результата.")
        draft = replace(draft, expected=text, interim=None)
        if draft.due > _today():
            return _prompt(replace(draft, step="interim"))
    elif draft.step == "interim":
        interim = None if skip else _date(text)
        if not skip and (not interim or not _today() <= interim < draft.due):
            return _prompt(draft, "Проверь дату.")
        draft = replace(draft, interim=interim)
    else:
        raise ValueError("Unknown draft step")
    return _prompt(replace(draft, step="confirm", confirmation=secrets.token_urlsafe(9)))
