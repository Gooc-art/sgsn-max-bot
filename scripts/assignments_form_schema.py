"""Manage the DiTable assignment-entry columns and their dedicated grid view."""

from __future__ import annotations

import json
from urllib.parse import quote, urlencode

import assignments
import ditable


WORK_VIEW = "Постановка поручений"
HIDDEN_FIELDS = ("Участники", "Исполнитель", assignments.DIRECT_SYNC)
NEW_FIELDS = (
    *((assignments.TASKS, name, "link") for name in assignments.DIRECT_ROLES),
    (assignments.TASKS, assignments.DIRECT_SYNC, "text"),
    (assignments.PARTICIPANTS, assignments.EXCLUDED, "text"),
)
BASE_LINKS = (
    (assignments.EMPLOYEES, "Управление", (assignments.UNITS,)),
    (assignments.TASKS, "Исполнитель", (assignments.EMPLOYEES,)),
    (assignments.TASKS, assignments.REPORTER, (assignments.EMPLOYEES, assignments.PARTICIPANTS)),
    (assignments.PARTICIPANTS, "Поручение", (assignments.TASKS,)),
    (assignments.PARTICIPANTS, "Сотрудник", (assignments.EMPLOYEES,)),
    (assignments.REPORTS, "Поручение", (assignments.TASKS,)),
    (assignments.REPORTS, "Участник", (assignments.PARTICIPANTS,)),
)
WRITE_ERRORS = (OSError, RuntimeError, json.JSONDecodeError)


class SchemaError(ValueError):
    """The assignment schema or view does not match the metadata contract."""


def _column(table: dict, name: str) -> dict | None:
    matches = [column for column in table["columns"] if column["name"] == name]
    if len(matches) > 1:
        raise SchemaError(f"Неоднозначное поле «{table['name']} / {name}».")
    return matches[0] if matches else None


def _require_column(table: dict, name: str, kind: str) -> dict:
    column = _column(table, name)
    if (column is None or column.get("type") != kind or not isinstance(column.get("key"), str)
            or not column["key"]):
        raise SchemaError(f"Проверьте поле «{table['name']} / {name}» ({kind}).")
    return column


def _require_link(table: dict, name: str, targets: tuple[str, ...], *, multiple: bool) -> dict:
    column = _require_column(table, name, "link")
    data = column.get("data") or {}
    if (not isinstance(data, dict) or not isinstance(data.get("link_id"), str) or not data["link_id"]
            or data.get("table_id") != table["_id"] or data.get("other_table_id") not in targets
            or data.get("is_multiple", False) is not multiple):
        raise SchemaError(f"Проверьте таблицу-источник и кратность связи «{table['name']} / {name}».")
    return data


def _read_schema(client: ditable.Ditable) -> tuple[dict[str, dict], set[tuple[str, str]]]:
    metadata = client.base_request("GET", "/metadata/")["metadata"]
    tables = {}
    for name in (assignments.TASKS, assignments.EMPLOYEES, assignments.PARTICIPANTS,
                 assignments.REPORTS, assignments.UNITS):
        matches = [table for table in metadata["tables"] if table["name"] == name]
        if (len(matches) != 1 or not isinstance(matches[0].get("_id"), str) or not matches[0]["_id"]
                or not isinstance(matches[0].get("columns"), list)):
            raise SchemaError(f"Проверьте таблицу «{name}» в базе поручений.")
        tables[name] = matches[0]
    if len({table["_id"] for table in tables.values()}) != len(tables):
        raise SchemaError("Идентификаторы таблиц поручений должны различаться.")

    employees = tables[assignments.EMPLOYEES]
    name_column = _require_column(employees, "ФИО", "text")
    if employees["columns"][0]["name"] != "ФИО":
        raise SchemaError("Сделайте «ФИО» первым полем таблицы «Сотрудники».")
    _require_column(tables[assignments.TASKS], "Поручение", "text")
    _require_column(tables[assignments.PARTICIPANTS], "Роль", "single-select")
    link_ids = set()
    for table, field, target_names in BASE_LINKS:
        data = _require_link(tables[table], field, tuple(tables[target]["_id"] for target in target_names), multiple=False)
        link_ids.add(data["link_id"])

    missing = set()
    for table, field, kind in NEW_FIELDS:
        if _column(tables[table], field) is None:
            missing.add((table, field))
        elif kind == "link":
            data = _require_link(tables[table], field, (employees["_id"],), multiple=True)
            if (data["link_id"] in link_ids or data.get("is_row_from_view")
                    or data.get("display_column_key", name_column["key"]) != name_column["key"]):
                raise SchemaError(f"Проверьте отдельную связь «{field}» со справочником сотрудников по ФИО.")
            link_ids.add(data["link_id"])
        else:
            _require_column(tables[table], field, kind)
    return tables, missing


def ensure_schema(client: ditable.Ditable) -> tuple[str, ...]:
    """Ensure the five columns and return the names confirmed by successful inserts."""
    _, missing = _read_schema(client)
    added = []
    for table, field, kind in NEW_FIELDS:
        if (table, field) not in missing:
            continue
        body = {"table_name": table, "column_name": field, "column_type": kind}
        if kind == "link":
            # Insert Column accepts table names. The server supplies a multi-link and its reciprocal.
            body["column_data"] = {"table": table, "other_table": assignments.EMPLOYEES}
        try:
            client.base_request("POST", "/columns/", body)
        except WRITE_ERRORS:
            # A duplicate or a lost response may mean another request already succeeded.
            _, missing = _read_schema(client)
            if (table, field) in missing:
                raise
        else:
            _, missing = _read_schema(client)
            if (table, field) in missing:
                raise SchemaError(f"DiTable не подтвердила поле «{table} / {field}» после записи.")
            added.append(field)
    if missing:
        raise SchemaError("DiTable не подтвердила все поля постановки поручений.")
    return tuple(added)


def _work_view_matches(view: dict, hidden: list[str]) -> bool:
    actual = view.get("hidden_columns")
    return (view.get("name") == WORK_VIEW and view.get("type") == "table" and bool(view.get("_id"))
            and isinstance(actual, list) and len(actual) == len(hidden) and all(key in actual for key in hidden))


def ensure_work_view(client: ditable.Ditable) -> dict:
    """Create and verify the dedicated grid view after ensuring the assignment columns."""
    tables, missing = _read_schema(client)
    if missing:
        raise SchemaError("Сначала добавьте поля постановки поручений.")
    task_table = tables[assignments.TASKS]
    _require_link(task_table, "Участники", (tables[assignments.PARTICIPANTS]["_id"],), multiple=True)
    for field in ("Дата постановки", "Срок исполнения"):
        _require_column(task_table, field, "date")
    _require_column(task_table, assignments.PUBLICATION, "single-select")
    hidden = [_require_column(task_table, field, kind)["key"]
              for field, kind in zip(HIDDEN_FIELDS, ("link", "link", "text"))]
    if any(column["name"] not in HIDDEN_FIELDS and column.get("key") in hidden for column in task_table["columns"]):
        raise SchemaError("DiTable вернула один ключ для видимого и служебного поля.")

    query = urlencode({"table_name": assignments.TASKS})
    views_path = f"/views/?{query}"
    view_path = f"/views/{quote(WORK_VIEW, safe='')}/?{query}"
    views = client.base_request("GET", views_path)["views"]
    if any(view.get("name") == WORK_VIEW for view in views):
        existing = client.base_request("GET", view_path)
        if _work_view_matches(existing, hidden):
            return existing
        raise SchemaError(f"В базе уже есть представление «{WORK_VIEW}» с другими настройками.")

    try:
        created = client.base_request("POST", views_path, {
            "name": WORK_VIEW, "type": "table", "hidden_columns": hidden,
        })
    except WRITE_ERRORS:
        existing = client.base_request("GET", view_path)
        if _work_view_matches(existing, hidden):
            return existing
        raise

    view = client.base_request("GET", view_path)
    if _work_view_matches(view, hidden):
        return view
    # Older servers may ignore hidden_columns on creation. Update only the newly created view.
    if (view.get("name") != WORK_VIEW or view.get("type") != "table" or not created.get("_id")
            or view.get("_id") != created["_id"] or view.get("hidden_columns") != []):
        raise SchemaError(f"DiTable не подтвердила настройки нового представления «{WORK_VIEW}».")
    try:
        client.base_request("PUT", view_path, {"hidden_columns": hidden})
    except WRITE_ERRORS:
        view = client.base_request("GET", view_path)
        if view.get("_id") == created["_id"] and _work_view_matches(view, hidden):
            return view
        raise
    view = client.base_request("GET", view_path)
    if view.get("_id") != created["_id"] or not _work_view_matches(view, hidden):
        raise SchemaError(f"DiTable не подтвердила скрытые поля представления «{WORK_VIEW}».")
    return view


WORK_COLUMNS = (
    "Поручение", *assignments.DIRECT_ROLES, "Срок исполнения", "Ожидаемый результат", assignments.PUBLICATION,
)


def arrange_work_columns(client: ditable.Ditable) -> None:
    """Keep the original fields and links while moving entry fields next to the title."""
    def read():
        tables, missing = _read_schema(client)
        if missing:
            raise SchemaError("ДиТейбл ещё не подтвердил новые поля.")
        return {column["name"]: column["key"] for column in tables[assignments.TASKS]["columns"]}

    def move(field: str, anchor: str, keys: dict):
        client.base_request("PUT", "/columns/", {
            "op_type": "move_column", "table_name": assignments.TASKS,
            "column": keys[field], "target_column": keys[anchor],
        })
        actual = read()
        if actual != keys or next(iter(actual)) != WORK_COLUMNS[0]:
            raise SchemaError("ДиТейбл вернул неожиданные поля после изменения порядка.")
        return actual

    keys = read()
    if not set(WORK_COLUMNS) <= keys.keys() or next(iter(keys)) != WORK_COLUMNS[0]:
        raise SchemaError("Не удалось определить рабочие поля поручения.")
    direction = None
    for index, field in enumerate(WORK_COLUMNS[1:], 1):
        current = list(keys)
        if current[index] == field:
            continue
        # Servers accept a target column. Read its observed placement before
        # choosing the anchor for the rest of the fields.
        if direction is None:
            anchor = current[index]
            keys = move(field, anchor, keys)
            actual = list(keys)
            if actual.index(field) + 1 == actual.index(anchor):
                direction = "before"
            elif actual.index(field) - 1 == actual.index(anchor):
                direction = "after"
            else:
                raise SchemaError("ДиТейбл не подтвердил положение рядом с опорным полем.")
            if actual[index] == field:
                continue
        current = list(keys)
        anchor = current[index] if direction == "before" else WORK_COLUMNS[index - 1]
        keys = move(field, anchor, keys)
        if tuple(list(keys)[:index + 1]) != WORK_COLUMNS[:index + 1]:
            raise SchemaError("ДиТейбл не подтвердил рабочий порядок колонок.")
