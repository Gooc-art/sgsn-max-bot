"""Предварительный просмотр и восстановление заголовков поручений в ДИТейбле."""

from __future__ import annotations

import argparse
import hashlib
import re
from collections import Counter
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path

import assignments as a
import ditable


TITLE = "Поручение"
DESIGNATION = "Назначение"
PARTICIPANTS_LINK = "Участники"


@dataclass(frozen=True)
class TitleRecovery:
    task_id: str
    participant_id: str
    title: str


class TitleRecoveryUncertain(RuntimeError):
    def __init__(self, recovery: TitleRecovery) -> None:
        super().__init__("ДИТейбл не подтвердил восстановление заголовка. Проверьте ячейку перед повтором.")
        self.recovery = recovery


@dataclass(frozen=True)
class _Columns:
    title: dict
    participants: dict
    designation: dict
    task: dict
    publication: dict | None


def _read_columns(client: ditable.Ditable) -> _Columns:
    tables = client.base_request("GET", "/metadata/")["metadata"]["tables"]
    by_name = {table["name"]: table for table in tables}
    try:
        tasks = by_name[a.TASKS]
        participants = by_name[a.PARTICIPANTS]
        task_columns = {column["name"]: column for column in tasks["columns"]}
        participant_columns = {column["name"]: column for column in participants["columns"]}
        columns = _Columns(task_columns[TITLE], task_columns[PARTICIPANTS_LINK], participant_columns[DESIGNATION],
                           participant_columns[TITLE], task_columns.get(a.PUBLICATION))
        forward = columns.task.get("data") or {}
        reverse = columns.participants.get("data") or {}
        if (columns.title["type"] == columns.designation["type"] == "text"
                and columns.designation["key"] == "0000"
                and columns.task["type"] == columns.participants["type"] == "link"
                and participants["_id"] != tasks["_id"]
                and forward.get("link_id") and forward.get("link_id") == reverse.get("link_id")
                and forward.get("table_id") == reverse.get("other_table_id") == participants["_id"]
                and forward.get("other_table_id") == reverse.get("table_id") == tasks["_id"]
                and not forward.get("is_multiple")):
            return columns
    except KeyError:
        pass
    raise ValueError("Поля поручений и участников не соответствуют ожидаемой схеме ДИТейбла.")


def _blank(value: object) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _unpublished_participant(task: dict, columns: _Columns) -> str:
    publication = (ditable._cell(task, columns.publication) if columns.publication
                   else task.get(a.PUBLICATION))
    if _blank(ditable._cell(task, columns.title)) and _blank(publication):
        return a.one_link(ditable._cell(task, columns.participants))
    return ""


def _source_title(client: ditable.Ditable, columns: _Columns, participant_id: str, task_id: str) -> str:
    participant = client._read_row(a.PARTICIPANTS, participant_id)
    if a.one_link(ditable._cell(participant, columns.task)) == task_id:
        value = ditable._cell(participant, columns.designation)
        if isinstance(value, str):
            return value.strip()
    return ""


def _write_recovery(client: ditable.Ditable, columns: _Columns, recovery: TitleRecovery) -> None:
    try:
        client.update_rows(a.TASKS, [{"row_id": recovery.task_id, "row": {TITLE: recovery.title}}])
    except (OSError, RuntimeError, ValueError):
        # A failed response can follow a successful write. Read back once without retrying the write.
        pass
    try:
        task = client._read_row(a.TASKS, recovery.task_id)
        if ditable._cell(task, columns.title) == recovery.title:
            return
    except (OSError, RuntimeError, ValueError) as error:
        raise TitleRecoveryUncertain(recovery) from error
    raise TitleRecoveryUncertain(recovery)


def _fingerprint(title: str) -> str:
    return hashlib.sha256(title.encode("utf-8")).hexdigest()


def recover_titles(client: ditable.Ditable, *, allowed_titles: Collection[str] = (),
                   allowed_fingerprints: Collection[str] = (), apply: bool = False) -> list[TitleRecovery]:
    """Return preview candidates, or applied and verified recoveries with apply=True."""
    fingerprints = {value.strip().lower() for value in allowed_fingerprints}
    if any(not re.fullmatch(r"[0-9a-f]{64}", value) for value in fingerprints):
        raise ValueError("Отпечаток заголовка должен быть шестнадцатеричной строкой SHA-256.")
    fingerprints.update(_fingerprint(title.strip()) for title in allowed_titles if title.strip())
    if not 1 <= len(fingerprints) <= 2:
        raise ValueError("Укажите один или два разных точных заголовка для восстановления.")

    columns = _read_columns(client)
    tasks = client.list_rows(a.TASKS)
    used_titles = {value.strip() for task in tasks if isinstance(value := ditable._cell(task, columns.title), str)}
    candidates = []
    for task in tasks:
        task_id = task.get("_id")
        if not isinstance(task_id, str) or not ditable.ROW_ID.fullmatch(task_id):
            continue
        participant_id = _unpublished_participant(task, columns)
        if participant_id:
            title = _source_title(client, columns, participant_id, task_id)
            if title and title not in used_titles and _fingerprint(title) in fingerprints:
                candidates.append(TitleRecovery(task_id, participant_id, title))
    occurrences = Counter(candidate.title for candidate in candidates)
    unambiguous = [candidate for candidate in candidates if occurrences[candidate.title] == 1]
    if not apply:
        return unambiguous

    restored = []
    for candidate in unambiguous:
        if _source_title(client, columns, candidate.participant_id, candidate.task_id) != candidate.title:
            continue
        # Re-read the destination last to minimize the gap before the write.
        task = client._read_row(a.TASKS, candidate.task_id)
        if _unpublished_participant(task, columns) == candidate.participant_id:
            _write_recovery(client, columns, candidate)
            restored.append(candidate)
    return restored


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    titles = parser.add_mutually_exclusive_group(required=True)
    titles.add_argument("--titles-file", type=Path,
                        help="Файл UTF-8 с одним или двумя точными заголовками, каждый на своей строке.")
    titles.add_argument("--title-fingerprint", action="append", default=[],
                        help="SHA-256 заголовка в UTF-8 без внешних пробелов. Можно указать дважды.")
    parser.add_argument("--apply", action="store_true", help="Записать и проверить найденные заголовки.")
    args = parser.parse_args()
    token = a.configured_token()
    if not token:
        parser.exit(2, "Задайте SGSN_ASSIGNMENTS_DITABLE_API_TOKEN для базы поручений.\n")
    allowed_titles = []
    if args.titles_file:
        try:
            allowed_titles = args.titles_file.read_text(encoding="utf-8-sig").splitlines()
        except (OSError, UnicodeError):
            parser.exit(2, "Не удалось прочитать файл заголовков в кодировке UTF-8.\n")
    try:
        recovered = recover_titles(ditable.Ditable(token), allowed_titles=allowed_titles,
                                   allowed_fingerprints=args.title_fingerprint, apply=args.apply)
    except (ValueError, TitleRecoveryUncertain) as error:
        parser.exit(1, f"{error}\n")
    print(f"{'Восстановлено' if args.apply else 'Найдено для восстановления'} заголовков — {len(recovered)}")


if __name__ == "__main__":
    main()
