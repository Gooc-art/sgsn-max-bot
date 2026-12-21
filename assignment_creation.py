"""Private MAX conversation for managers issuing assignments in DiTable."""

from __future__ import annotations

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
    if not (viewer.service_manager or viewer.manager) or (draft and viewer.employee_id != draft.manager_id):
        raise PermissionError("Only a configured manager can issue an assignment")
    available = {}
    for row_id, row in staff.items():
        unit = units.get(assignments.one_link(row.get("Управление")), "")
        name = assignments.text(row, "ФИО")
        if (name and isinstance(row_id, str) and assignments.ROW_ID.fullmatch(row_id)
                and viewer.can_manage(unit, row_id)):
            available[row_id] = Employee(row_id, name, unit)
    return viewer.employee_id, available


def _search_key(value: str) -> str:
    return " ".join(value.casefold().replace("ё", "е").split())


def _choose(client: ditable.Ditable, user_id: str, draft: Draft | None, action: str, text: str) -> Response:
    manager_id, available = _employees(client, user_id, draft)
    if not available:
        return "Нет сотрудников, которым ты можешь дать поручение.", [CANCEL], None
    if draft is None:
        draft = Draft(user_id, manager_id)
    if action.startswith(START + ":employee:"):
        employee = available.get(action.removeprefix(START + ":employee:"))
        if employee is None:
            raise PermissionError("Assignee outside manager scope")
        return _prompt(replace(draft, step="title", employee=employee))
    if action == INPUT or action == START + ":clear":
        draft = replace(draft, query=_search_key(text) if action == INPUT else "")
    matches = sorted(
        (person for person in available.values() if draft.query in _search_key(f"{person.name} {person.unit}")),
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
    return message, [*rows, CANCEL], draft


def _prompt(draft: Draft, notice: str = "") -> Response:
    rows = []
    if draft.step == "title":
        message = f"Исполнитель — {draft.employee.label}.\nНапиши название поручения до {TITLE_LIMIT} символов."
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
        message = (f"Проверь поручение\n\n{draft.title}\nИсполнитель — {draft.employee.label}\n"
                   f"Срок исполнения — {draft.due:%d.%m.%Y}\nПромежуточный отчёт — {interim}\n\n"
                   f"Ожидаемый результат\n{draft.expected}")
        rows.append([("✅ Создать поручение", f"{START}:confirm:{draft.confirmation}")])
    return (notice + "\n\n" if notice else "") + message, [*rows, NAV], draft


def _save(client: ditable.Ditable, draft: Draft, action: str) -> Response:
    with assignments.UPDATE_LOCK:
        if not draft.confirmation:
            return "Подтверждение устарело. Проверь список поручений.", [TASK_LIST], None
        if action != f"{START}:confirm:{draft.confirmation}":
            return _prompt(draft, "Подтверждение устарело. Проверь текущий черновик.")
        # Consume this exact confirmation before any write, even on a timeout.
        draft.confirmation = ""
        _, available = _employees(client, draft.user_id, draft)
        if not draft.employee or available.get(draft.employee.id) != draft.employee:
            raise PermissionError("Assignee changed or no longer available")
        today = _today()
        if draft.due < today:
            return _prompt(replace(draft, step="due"), "Срок исполнения уже прошёл.")
        if draft.interim and not today <= draft.interim < draft.due:
            return _prompt(replace(draft, step="expected" if today == draft.due else "interim"),
                           "Срок промежуточного отчёта уже прошёл.")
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
    if not any(assignments.manager_roles(user_id)):
        raise PermissionError("Only a configured manager can issue an assignment")
    if action == START:
        return _choose(client, user_id, None, action, "")
    if draft is None:
        return "Черновик уже недоступен. Проверь список поручений.", [TASK_LIST], None
    if draft.user_id != user_id:
        raise PermissionError("Draft belongs to another manager")
    text = text.strip()
    if draft.step == "choose":
        return _choose(client, user_id, draft, action, text)
    if action == START + ":back":
        if draft.step == "title":
            return _choose(client, user_id, replace(draft, step="choose"), action, "")
        previous = {"due": "title", "expected": "due", "interim": "expected", "confirm": "interim"}[draft.step]
        if previous == "interim" and draft.due <= _today():
            previous = "expected"
        return _prompt(replace(draft, step=previous, confirmation=""))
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
