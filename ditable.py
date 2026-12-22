from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

import employee_registry


ORIGIN = "https://ditable.yanao.ru"
TABLE_NAME = os.environ.get("SGSN_DITABLE_TABLE", "MAX ID сотрудников").strip()
FIELDS = ("ФИО", "MAX ID", "Результат сверки")
PAGE_SIZE = 100
SYNC_INTERVAL_SECONDS = 60
ROW_ID = re.compile(r"[A-Za-z0-9_-]{1,48}")


# Physical names may be changed in place. Keep the bot schema stable across
# rolling updates and normalize only the five-table assignments base.
CARD_LABELS = {
    "Поручения": {
        "Поручение": "Наименование поручения",
        "Рассылка в MAX": "Опубликовать в MAX",
    },
    "Участники поручений": {
        "Назначение": "Участник и роль · авто",
        "Срок участника": "Личный срок",
        "Комментарий участника": "Комментарий · Заполняется из MAX",
    },
    "Отчёты": {
        "Вид": "Вид отчёта · Заполняется из MAX",
        "Результат": "Результат · Заполняется из MAX",
        "Ссылка РСЭД": "Ссылка РСЭД · Заполняется из MAX",
        "Файлы": "Файлы · Заполняется из MAX",
        "Замечание": "Замечание проверяющего · Из MAX",
    },
}


class LinkedRowUncertain(RuntimeError):
    """A linked row change could not be verified. Check row_id before retrying."""

    def __init__(self, row_id: str) -> None:
        super().__init__("DITABLE could not confirm the final state of the linked row")
        self.row_id = row_id


def _inserted_row_id(result: dict) -> str:
    # Legacy returns the row itself. The gateway returns first_row and/or row_ids.
    row = result.get("first_row", result)
    row_id = row.get("_id") if isinstance(row, dict) else None
    if "row_ids" in result:
        ids = result["row_ids"]
        if not isinstance(ids, list) or len(ids) != 1:
            raise RuntimeError("DITABLE returned an ambiguous row list")
        only_id = ids[0].get("_id") if isinstance(ids[0], dict) else ids[0]
        if row_id is not None and row_id != only_id:
            raise RuntimeError("DITABLE returned conflicting row IDs")
        row_id = only_id
    if result.get("inserted_row_count", 1) != 1 or not isinstance(row_id, str) or not ROW_ID.fullmatch(row_id):
        raise RuntimeError("DITABLE did not identify one new row")
    return row_id


def _cell(row: dict, column: dict) -> object:
    value = row.get(column["name"], row.get(column["key"]))
    if column["type"] == "long-text" and isinstance(value, dict):
        return value.get("text")
    if column["type"] == "date" and isinstance(value, str):
        return value[:10]
    if column["type"] == "single-select" and column["name"] not in row:
        for option in (column.get("data") or {}).get("options", []):
            if option["id"] == value:
                return option["name"]
    return value


def _matches_cell(row: dict, column: dict, expected: object) -> bool:
    actual = _cell(row, column)
    if column["type"] == "file":
        # DiTable may add upload_time, uid and other server metadata.
        return (isinstance(actual, list) and isinstance(expected, list) and len(actual) == len(expected)
                and all(isinstance(item, dict) and isinstance(stored, dict)
                        and item["name"] == stored.get("name") and item["url"] == stored.get("url")
                        for item, stored in zip(expected, actual)))
    return actual == expected or (expected == "" and actual is None)


def enabled() -> bool:
    return bool(os.environ.get("SGSN_DITABLE_API_TOKEN", "").strip())


class Ditable:
    def __init__(self, api_token: str | None = None) -> None:
        self.api_token = (api_token if api_token is not None else os.environ.get("SGSN_DITABLE_API_TOKEN", "")).strip()
        self.access_token = ""
        self.base_path = ""
        self.base_uuid = ""
        self.gateway = False
        self.card_columns: dict[str, dict[str, str]] | None = None

    def _normalize_schema(self, metadata: dict) -> None:
        tables = {table["name"]: table for table in metadata["tables"]}
        names = {}
        if {"Управления", "Сотрудники", *CARD_LABELS} <= tables.keys():
            for table, aliases in CARD_LABELS.items():
                inverse = {visible: key for key, visible in aliases.items()}
                columns = names[table] = {}
                for col in tables[table]["columns"]:
                    actual = col["name"]
                    key = inverse.get(actual, actual)
                    if key in columns:
                        raise ValueError("Ambiguous assignment column alias")
                    columns[key] = actual
                    col["name"] = key
        self.card_columns = names

    def _metadata(self) -> dict:
        metadata = self.base_request("GET", "/metadata/")["metadata"]
        if self.card_columns is None:
            self._normalize_schema(metadata)
        return metadata

    def _card_names(self, table: str | None) -> dict[str, str]:
        if table not in CARD_LABELS:
            return {}
        if self.card_columns is None:
            self._metadata()
        return (self.card_columns or {}).get(table, {})

    def _normalize_row(self, table: str | None, row: dict) -> dict:
        columns = self._card_names(table)
        if columns:
            for name, alias in CARD_LABELS[table].items():
                if alias in row:
                    if name in row:
                        raise ValueError("Ambiguous assignment cell")
                    row[name] = row.pop(alias)
            if table == "Поручения":
                # The API omits empty cells. Recognize drafts before the first fill.
                for field in ("№ поручения", "Полный текст поручения"):
                    if field in columns:
                        row.setdefault(field, None)
        return row

    def request(self, method: str, path: str, token: str, body: dict | None = None) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(
            ORIGIN + path, method=method, data=data,
            headers={"Accept": "application/json", "Content-Type": "application/json"},
        )
        request.add_unredirected_header("Authorization", f"Token {token}")
        with urllib.request.urlopen(request, timeout=15) as response:
            try:
                result = json.load(response)
            except json.JSONDecodeError:
                # The DiTable gateway may acknowledge a link POST without JSON.
                # All link writers read the resulting relation before accepting it.
                if (method not in {"POST", "PUT"} or not path.endswith(("/links/", "/batch-update-links/"))
                        or not 200 <= response.status < 300):
                    raise
                result = {}
        if not isinstance(result, dict) or result.get("error_message") or result.get("success") is False:
            raise RuntimeError("DITABLE did not accept the request")
        return result

    def authenticate(self) -> dict:
        data = self.request("GET", "/api/v2.1/dtable/app-access-token/", self.api_token)
        base_uuid = data["dtable_uuid"]
        uuid.UUID(base_uuid)
        self.base_uuid = base_uuid
        self.gateway = data.get("use_api_gateway") is True
        api_path = "/api-gateway/api/v2" if self.gateway else "/dtable-server/api/v1"
        self.base_path = f"{api_path}/dtables/{base_uuid}"
        self.access_token = data["access_token"]
        return data

    def base_request(self, method: str, path: str, body: dict | None = None) -> dict:
        if not self.access_token:
            self.authenticate()
        try:
            result = self.request(method, self.base_path + path, self.access_token, body)
            if method == "GET" and path == "/metadata/":
                self._normalize_schema(result["metadata"])
            return result
        except urllib.error.HTTPError as error:
            if error.code in {401, 403}:
                self.access_token = ""
            raise

    def find_table(self) -> dict | None:
        metadata = self.base_request("GET", "/metadata/")["metadata"]
        return next((table for table in metadata["tables"] if table["name"] == TABLE_NAME), None)

    def ensure_table(self) -> dict:
        table = self.find_table()
        if table is None:
            self.base_request("POST", "/tables/", {
                "table_name": TABLE_NAME,
                "lang": "en",
                "columns": [{"column_name": name, "column_type": "text"} for name in FIELDS],
            })
            table = self.find_table()
        if table is None:
            raise RuntimeError("DITABLE did not return the new table")
        available = {column["name"] for column in table["columns"] if column["type"] == "text"}
        if not available.issuperset(FIELDS):
            raise ValueError("The DITABLE employee table needs the three text columns")
        return table

    def list_rows(self, table_name: str | None = None) -> list[dict]:
        rows = []
        seen_ids = set()
        while True:
            query = urllib.parse.urlencode({
                "table_name": TABLE_NAME if table_name is None else table_name,
                "start": len(rows), "limit": PAGE_SIZE, "convert_keys": "true",
            })
            page = self.base_request("GET", f"/rows/?{query}")["rows"]
            ids = {row["_id"] for row in page}
            if seen_ids.intersection(ids):
                raise RuntimeError("DITABLE returned a repeated page")
            seen_ids.update(ids)
            rows.extend(self._normalize_row(table_name, row) for row in page)
            if len(page) < PAGE_SIZE:
                return rows

    def update_rows(self, table_name: str, updates: list[dict]) -> None:
        if any(set(item["row"]) & CARD_LABELS.get(table_name, {}).keys() for item in updates):
            columns = self._card_names(table_name)
            updates = [{**item, "row": {columns.get(field, field): value
                                         for field, value in item["row"].items()}} for item in updates]
        path = "/rows/" if self.gateway else "/batch-update-rows/"
        for start in range(0, len(updates), PAGE_SIZE):
            self.base_request("PUT", path, {"table_name": table_name, "updates": updates[start:start + PAGE_SIZE]})

    def _read_row(self, table_name: str, row_id: str) -> dict:
        query = urllib.parse.urlencode({
            "table_name": table_name, "convert_keys" if self.gateway else "convert": "true",
        })
        row = self.base_request("GET", f"/rows/{row_id}/?{query}")
        if row.get("_id") != row_id:
            raise RuntimeError("DITABLE did not return the requested row")
        return self._normalize_row(table_name, row)

    def _discard_new_row(self, table_name: str, row_id: str) -> None:
        ids = {"row_ids": [row_id]} if self.gateway else {"row_id": row_id}
        try:
            deleted = self.base_request("DELETE", "/rows/", {"table_name": table_name, **ids})
        except Exception as error:
            raise LinkedRowUncertain(row_id) from error
        confirmed = deleted["deleted_rows"] == 1 if "deleted_rows" in deleted else deleted.get("success") is True
        if not confirmed:
            raise LinkedRowUncertain(row_id)

    def _add_relations(self, table: dict, row_id: str, link: dict, target: dict, target_rows: list[str]) -> None:
        if self.gateway:
            tables = {"table_id": table["_id"], "other_table_id": target["_id"]}
        else:
            tables = {"table_name": table["name"], "other_table_name": target["name"]}
        if not self.gateway and len(target_rows) == 1:
            relation = {"table_row_id": row_id, "other_table_row_id": target_rows[0]}
        else:
            relation = {"other_rows_ids_map": {row_id: target_rows}}
        self.base_request("POST", "/links/", {"link_id": link["data"]["link_id"], **tables, **relation})

    def _link_imported_draft(self, table: dict, row_id: str, link: dict, target: dict, target_row: str) -> None:
        """Use the alternate DiTable routes only if a fresh draft link is still empty."""
        def saved() -> bool:
            value = _cell(self._read_row(table["name"], row_id), link)
            if value is None or value == []:
                return False
            item = value[0] if isinstance(value, list) and len(value) == 1 else None
            if (item.get("row_id") if isinstance(item, dict) else item) != target_row:
                raise LinkedRowUncertain(row_id)
            return True

        self._add_relations(table, row_id, link, target, [target_row])
        if saved():
            return
        names = {"table_name": table["name"], "other_table_name": target["name"]}
        link_id = {"link_id": link["data"]["link_id"]}
        body = {**names, **link_id, "table_row_id": row_id, "other_table_row_id": target_row}
        legacy = f"/dtable-server/api/v1/dtables/{self.base_uuid}/links/"
        gateway = f"/api-gateway/api/v2/dtables/{self.base_uuid}/links/"
        mapping = {"other_rows_ids_map": {row_id: [target_row]}}
        ids = {"table_id": table["_id"], "other_table_id": target["_id"]}
        candidates = [
            ("POST", gateway, {**names, **link_id, **mapping}),
            ("POST", legacy, body),
            # PUT here addresses only the fresh draft's still-empty field.
            ("PUT", gateway, {**ids, **link_id, **mapping}),
            ("PUT", legacy, {**names, **link_id, "row_id": row_id, "other_rows_ids": [target_row]}),
            ("PUT", legacy.replace("/links/", "/batch-update-links/"),
             {**names, **link_id, "row_id_list": [row_id], **mapping}),
        ]
        for method, path, data in candidates:
            try:
                self.request(method, path, self.access_token, data)
            except urllib.error.HTTPError as error:
                if error.code not in {400, 404, 405, 422}:
                    raise
            if saved():
                return
        raise RuntimeError("DiTable did not persist the links after trying the supported routes")

    def add_staff_links_if_empty(self, table_name: str, row_id: str, field: str, other_table: str,
                                 target_rows: list[str]) -> None:
        """Backfill one staff field without replacing links or completing a partial selection."""
        if not isinstance(target_rows, list) or not target_rows:
            raise ValueError("A nonempty list of linked staff IDs is required")
        targets = target_rows.copy()
        if any(not isinstance(item, str) or not ROW_ID.fullmatch(item) for item in [row_id, *targets]):
            raise ValueError("Invalid linked row ID")
        wanted = set(targets)
        if len(wanted) != len(targets):
            raise ValueError("Duplicate linked staff IDs")

        tables = self._metadata()["tables"]
        # A name must identify exactly one table or column before we can write.
        table, = (t for t in tables if t["name"] == table_name)
        target, = (t for t in tables if t["name"] == other_table)
        link, = (c for c in table["columns"] if c["name"] == field)
        data = link.get("data") or {}
        if (link.get("type") != "link" or not isinstance(data, dict) or data.get("is_multiple") is not True
                or not all(isinstance(value, str) and value for value in (
                    table.get("_id"), target.get("_id"), link.get("key"), data.get("link_id")))
                or data.get("table_id") != table["_id"] or data.get("other_table_id") != target["_id"]):
            raise ValueError("The DITABLE multiple link does not match the requested tables")
        for column in target.get("columns", []):
            reverse = column.get("data") or {}
            if (column.get("type") == "link" and reverse.get("link_id") == data["link_id"]
                    and reverse.get("is_multiple") is not True):
                raise ValueError("The reverse staff link could displace an existing assignment")

        def already_set() -> bool:
            row = self._read_row(table_name, row_id)
            if field in row and link["key"] in row and row[field] != row[link["key"]]:
                raise ValueError("Ambiguous DITABLE staff selection")
            items = _cell(row, link)
            if items is None or items == []:  # Sparse rows can omit empty cells.
                return False
            if not isinstance(items, list):
                raise ValueError("Invalid DITABLE staff selection")
            ids = [item.get("row_id") if isinstance(item, dict) else item for item in items]
            if len(ids) != len(wanted) or not all(isinstance(item, str) for item in ids) or set(ids) != wanted:
                raise ValueError("The staff selection already contains different links")
            return True

        if already_set():
            return
        for staff_id in targets:
            self._read_row(other_table, staff_id)
        # SeaTable has no conditional link write. Recheck after validating the
        # staff, then use a single additive POST. PUT would replace concurrent edits.
        if already_set():
            return
        post_error = None
        try:
            self._add_relations(table, row_id, link, target, targets)
        except Exception as error:
            # A timeout can hide a successful write. Verify without retrying.
            post_error = error
        try:
            if already_set():
                return
        except Exception as error:
            raise LinkedRowUncertain(row_id) from error
        raise LinkedRowUncertain(row_id) from post_error

    def link_empty_cell(self, table_name: str, row_id: str, field: str, target_name: str, target_row: str) -> None:
        if not ROW_ID.fullmatch(row_id) or not ROW_ID.fullmatch(target_row):
            raise ValueError("Invalid linked row ID")
        tables = {t["name"]: t for t in self._metadata()["tables"]}
        table, target = tables[table_name], tables[target_name]
        link = next(c for c in table["columns"] if c["name"] == field)
        data = link.get("data") or {}
        if (link["type"] != "link" or data.get("is_multiple") or not data.get("link_id")
                or data.get("table_id") != table["_id"] or data.get("other_table_id") != target["_id"]):
            raise ValueError("The DITABLE single link does not match the requested tables")
        if _cell(self._read_row(table_name, row_id), link):
            raise ValueError("The link is already set")
        self._read_row(target_name, target_row)
        self._add_relations(table, row_id, link, target, [target_row])
        result = _cell(self._read_row(table_name, row_id), link)
        item = result[0] if isinstance(result, list) and len(result) == 1 else None
        if (item.get("row_id") if isinstance(item, dict) else item) != target_row:
            raise LinkedRowUncertain(row_id)

    def append_linked_row(self, table_name: str, values: dict, link_column: str,
                          other_table: str, other_row_id: str, *,
                          additional_links: tuple[tuple[str, str, str], ...] = ()) -> str:
        """Publish the supplied fields once each requested relation is verified."""
        tables = {t["name"]: t for t in self._metadata()["tables"]}
        table = tables[table_name]
        columns = {c["name"]: c for c in table["columns"]}
        requested = ((link_column, other_table, other_row_id), *additional_links)
        if len({name for name, _, _ in requested}) != len(requested):
            raise ValueError("Duplicate link column")
        relations = []
        for name, target_name, target_row in requested:
            if not isinstance(target_row, str) or not ROW_ID.fullmatch(target_row):
                raise ValueError("Invalid linked row ID")
            target, link = tables[target_name], columns[name]
            data = link.get("data") or {}
            if (link["type"] != "link" or not data.get("link_id")
                    or data.get("table_id") != table["_id"] or data.get("other_table_id") != target["_id"]):
                raise ValueError("The DITABLE link does not match the requested tables")
            relations.append((link, target, target_row))
        if any(name not in columns or columns[name]["type"] == "link" for name in values):
            raise ValueError("Invalid DITABLE row fields")
        title = next((name for name in values if columns[name]["type"] == "text"), None)
        if not title:
            raise ValueError("A text column is required for the DITABLE draft")
        for _, target, target_row in relations:
            self._read_row(target["name"], target_row)

        # SeaTable ignores {}. An empty text cell creates a blank draft even if
        # the append response is lost, without publishing an unassigned task.
        draft = {self._card_names(table_name).get(title, title): ""}
        body = {"rows": [draft]} if self.gateway else {"row": draft}
        row_id = _inserted_row_id(self.base_request("POST", "/rows/", {
            "table_name": table_name, "apply_default": False, **body,
        }))

        def read_linked() -> dict:
            row = self._read_row(table_name, row_id)
            for link, _, target_row in relations:
                links = _cell(row, link)
                item = links[0] if isinstance(links, list) and len(links) == 1 else None
                if (item.get("row_id") if isinstance(item, dict) else item) != target_row:
                    raise RuntimeError("DITABLE did not confirm the requested link")
            return row

        try:
            for link, target, target_row in relations:
                if self._card_names("Поручения").get("Поручение") == "Наименование поручения":
                    self._link_imported_draft(table, row_id, link, target, target_row)
                else:
                    self._add_relations(table, row_id, link, target, [target_row])
            read_linked()
        except Exception:
            self._discard_new_row(table_name, row_id)
            raise

        # A timeout during PUT can still mean the server applied the write.
        # Never erase a submitted report or its attachments after this point.
        try:
            self.update_rows(table_name, [{"row_id": row_id, "row": values}])
            saved = read_linked()
            confirmed = all(_matches_cell(saved, columns[name], value) for name, value in values.items())
        except Exception as error:
            raise LinkedRowUncertain(row_id) from error
        if not confirmed:
            raise LinkedRowUncertain(row_id)
        return row_id

    def sync(self, rows: list[list[str]]) -> None:
        table = self.ensure_table()
        column_keys = {column["name"]: column["key"] for column in table["columns"]}
        current = {}
        for remote in self.list_rows():
            contents = {name: remote.get(name, remote.get(column_keys[name])) for name in FIELDS}
            user_id = contents["MAX ID"]
            if user_id:
                if user_id in current:
                    raise ValueError("The DITABLE employee table contains duplicate MAX IDs")
                current[user_id] = (remote["_id"], contents)

        updates, additions = [], []
        for row in rows:
            values = dict(zip(FIELDS, row))
            user_id = values["MAX ID"]
            if user_id not in current:
                additions.append(values)
            else:
                row_id, old_values = current[user_id]
                if old_values != values:
                    updates.append({"row_id": row_id, "row": values})

        append_path = "/rows/" if self.gateway else "/batch-append-rows/"
        self.update_rows(TABLE_NAME, updates)
        for start in range(0, len(additions), PAGE_SIZE):
            self.base_request("POST", append_path, {"table_name": TABLE_NAME, "rows": additions[start:start + PAGE_SIZE]})


def sync_forever() -> None:
    client = Ditable()
    last_synced = None
    while True:
        try:
            rows = employee_registry.registered_rows()[1:]
            if rows != last_synced:
                client.sync(rows)
                last_synced = rows
                print("DITABLE: employee list synced", file=sys.stderr)
        except Exception as error:
            status = f" HTTP {error.code}" if isinstance(error, urllib.error.HTTPError) else ""
            print(f"DITABLE sync failed: {type(error).__name__}{status}", file=sys.stderr)
        time.sleep(SYNC_INTERVAL_SECONDS)
