from __future__ import annotations

import json
import os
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


def enabled() -> bool:
    return bool(os.environ.get("SGSN_DITABLE_API_TOKEN", "").strip())


class Ditable:
    def __init__(self, api_token: str | None = None) -> None:
        self.api_token = (api_token if api_token is not None else os.environ.get("SGSN_DITABLE_API_TOKEN", "")).strip()
        self.access_token = ""
        self.base_path = ""
        self.base_uuid = ""
        self.gateway = False

    def request(self, method: str, path: str, token: str, body: dict | None = None) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(
            ORIGIN + path, method=method, data=data,
            headers={"Accept": "application/json", "Content-Type": "application/json"},
        )
        request.add_unredirected_header("Authorization", f"Token {token}")
        with urllib.request.urlopen(request, timeout=15) as response:
            result = json.load(response)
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
            return self.request(method, self.base_path + path, self.access_token, body)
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
            rows.extend(page)
            if len(page) < PAGE_SIZE:
                return rows

    def update_rows(self, table_name: str, updates: list[dict]) -> None:
        path = "/rows/" if self.gateway else "/batch-update-rows/"
        for start in range(0, len(updates), PAGE_SIZE):
            self.base_request("PUT", path, {"table_name": table_name, "updates": updates[start:start + PAGE_SIZE]})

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
