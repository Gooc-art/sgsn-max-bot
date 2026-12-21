"""Scoped DiTable report lifecycle shared by the MAX menu and its summary."""

from __future__ import annotations

import hashlib
import json
import secrets
from dataclasses import dataclass, field
from datetime import date, datetime
from urllib.parse import urlsplit

import assignment_files
import assignments as a
import ditable


def today() -> date:
    return datetime.now(a.TIMEZONE).date()


def document_url(value: str) -> bool:
    if len(value) > 800 or any(c.isspace() or ord(c) < 32 or c == "\\" for c in value):
        return False
    try:
        parts = urlsplit(value)
        return bool(parts.scheme == "https" and parts.hostname and not parts.username
                    and parts.password is None and parts.port in (None, 443))
    except ValueError:
        return False


class WorkflowError(Exception):
    """A safe, user-facing explanation of why a transition was refused."""


@dataclass(frozen=True)
class Report:
    id: str
    task_id: str
    kind: str
    status: str
    due: str
    submitted: str
    result: str
    url: str
    files: tuple[dict, ...]
    reviewer: str
    decided: str
    remark: str
    version: str

    def overdue(self, day: date) -> bool:
        return self.status in {a.WAITING, a.REVISION} and bool(self.due) and self.due < day.isoformat()


def parse_report(row: dict, task_id: str) -> Report:
    # Tie the approval button to what was actually shown, even on a same-day resubmission.
    version = hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()[:16]
    url = a.text(row, "Ссылка РСЭД")
    files = row.get("Файлы")
    return Report(
        row["_id"], task_id, a.text(row, "Вид"), a.text(row, "Проверка") or a.WAITING,
        a.iso_day(row, "Срок отчёта"), a.iso_day(row, "Дата сдачи"), a.text(row, "Результат"),
        url if document_url(url) else "",
        tuple(item for item in files if isinstance(item, dict)) if isinstance(files, list) else (),
        a.text(row, "Проверил"), a.iso_day(row, "Дата решения"), a.text(row, "Замечание"), version,
    )


@dataclass
class Overview:
    viewer: a.Viewer
    tasks: dict[str, a.Assignment]
    reports: dict[str, Report]
    by_task: dict[str, list[Report]]

    def task(self, task_id: str) -> a.Assignment:
        if task_id not in self.tasks:
            raise PermissionError
        return self.tasks[task_id]

    def report(self, report_id: str) -> Report:
        if report_id not in self.reports:
            raise PermissionError
        return self.reports[report_id]


def overview(client: ditable.Ditable, user_id: str) -> Overview:
    viewer, tasks = a.load(client, user_id)
    grouped = {task.id: [] for task in tasks}
    reports = {}
    if tasks:
        for row in client.list_rows(a.REPORTS):
            task_id = a.one_link(row.get("Поручение"))
            if task_id not in grouped or not a.ROW_ID.fullmatch(row["_id"]):
                continue
            report = parse_report(row, task_id)
            reports[report.id] = report
            grouped[task_id].append(report)
    for items in grouped.values():
        items.sort(key=lambda r: (r.status == a.ACCEPTED, r.due or "9999", r.id))
    return Overview(viewer, {task.id: task for task in tasks}, reports, grouped)


def submission_target(reports: list[Report], kind: str) -> Report | None:
    if kind not in {a.INTERIM, a.FINAL}:
        raise PermissionError
    current = [r for r in reports if r.kind == kind and r.status != a.ACCEPTED]
    if any(r.kind == a.FINAL and r.status in {a.ACCEPTED, a.PENDING} for r in reports):
        raise WorkflowError("Итоговый отчёт уже сдан. Решение можно посмотреть в отчётах.")
    if any(r.status == a.PENDING for r in current):
        raise WorkflowError("Отчёт уже на проверке. Дождитесь решения руководителя.")
    if any(r.status not in {a.WAITING, a.REVISION} for r in current):
        raise WorkflowError("Проверьте статус отчёта в ДИТейбле.")
    if kind == a.FINAL and len(current) > 1:
        raise WorkflowError("В ДИТейбле несколько итоговых отчётов. Уточните их у руководителя.")
    # Reuse a scheduled or returned row. A new interim is allowed after acceptance.
    return min(current, key=lambda r: (r.status != a.REVISION, r.due or "9999", r.id), default=None)


@dataclass(frozen=True)
class Draft:
    user_id: str
    task_id: str
    employee_id: str
    action: str
    report_id: str = ""
    version: str = ""
    text: str = ""
    url: str = ""
    file: dict | None = field(default=None, repr=False)
    nonce: str = field(default_factory=lambda: secrets.token_hex(12))


def begin(data: Overview, user_id: str, task_id: str, kind: str) -> Draft:
    task = data.task(task_id)
    if not data.viewer.can_edit(task) or task.state != a.ACTIVE:
        raise PermissionError
    report = submission_target(data.by_task[task.id], kind)
    return Draft(user_id, task.id, task.employee_id, kind,
                 report.id if report else "", report.version if report else "")


def review(data: Overview, user_id: str, report_id: str, version: str, decision: str) -> Draft:
    report = data.report(report_id)
    task = data.task(report.task_id)
    if (task.state != a.ACTIVE or not data.viewer.can_manage(task.unit, task.employee_id)
            or not data.viewer.name or decision not in {a.ACCEPTED, a.REVISION}
            or report.kind not in {a.INTERIM, a.FINAL}):
        raise PermissionError
    retry_close = report.kind == a.FINAL and decision == report.status == a.ACCEPTED
    if report.version != version or (report.status != a.PENDING and not retry_close):
        raise WorkflowError("Отчёт изменился. Откройте его заново перед проверкой.")
    return Draft(user_id, task.id, task.employee_id, decision, report.id, report.version)


def _update_report(client: ditable.Ditable, report: Report, values: dict) -> None:
    client.update_rows(a.REPORTS, [{"row_id": report.id, "row": values}])
    # A successful HTTP response alone does not confirm a decision. Read it
    # back before changing the assignment, especially before closing it.
    saved = next((row for row in client.list_rows(a.REPORTS) if row["_id"] == report.id), None)
    if (not saved or a.one_link(saved.get("Поручение")) != report.task_id
            or a.text(saved, "Вид") != report.kind):
        raise ditable.LinkedRowUncertain(report.id)
    for key, expected in values.items():
        if key == "Файлы":
            actual = [item.get("url") for item in saved.get(key) or []]
            expected = [item.get("url") for item in expected]
        elif key in {"Дата решения", "Дата сдачи"}:
            actual = a.iso_day(saved, key)
        else:
            actual = a.text(saved, key)
        if actual != expected:
            raise ditable.LinkedRowUncertain(report.id)


def _submit(client: ditable.Ditable, data: Overview, draft: Draft, token: str) -> str:
    expected = begin(data, draft.user_id, draft.task_id, draft.action)
    if (expected.report_id, expected.version) != (draft.report_id, draft.version):
        raise WorkflowError("Состав отчётов изменился. Откройте поручение заново.")
    if not 0 < len(draft.text.strip()) <= a.COMMENT_LIMIT or draft.url and not document_url(draft.url):
        raise WorkflowError("Проверьте результат и ссылку РСЭД.")
    task = data.task(draft.task_id)
    values = {"Дата сдачи": today().isoformat(), "Результат": draft.text, "Проверка": a.PENDING}
    if draft.url:
        values["Ссылка РСЭД"] = draft.url
    if draft.file:
        attachment = assignment_files.upload(client, draft.file, token)
        refreshed = overview(client, draft.user_id)
        current = begin(refreshed, draft.user_id, task.id, draft.action)
        if (current.employee_id, current.report_id, current.version) != (draft.employee_id, draft.report_id, draft.version):
            raise WorkflowError("За время загрузки поручение изменилось. Откройте его заново.")
        prior = data.report(draft.report_id).files if draft.report_id else ()
        values["Файлы"] = [*prior, attachment]
    if draft.report_id:
        # Keep the last reviewer's feedback visible during revision.
        _update_report(client, data.report(draft.report_id), values)
    else:
        values.update({"Название": f"{draft.action} отчёт · {task.title[:180]}", "Вид": draft.action})
        if draft.action == a.FINAL and task.due:
            values["Срок отчёта"] = task.due
        client.append_linked_row(a.REPORTS, values, "Поручение", a.TASKS, task.id)
    return f"{draft.action} отчёт отправлен на проверку."


def save(client: ditable.Ditable, user_id: str, draft: Draft, token: str) -> str:
    if draft.user_id != user_id:
        raise PermissionError
    with a.UPDATE_LOCK:
        data = overview(client, user_id)
        task = data.task(draft.task_id)
        if task.employee_id != draft.employee_id:
            raise PermissionError
        if draft.action in {a.INTERIM, a.FINAL}:
            notice = _submit(client, data, draft, token)
            changes = {a.PROGRESS: a.READY}
        else:
            expected = review(data, user_id, draft.report_id, draft.version, draft.action)
            if task.id != expected.task_id:
                raise PermissionError
            report = data.report(draft.report_id)
            accepted = draft.action == a.ACCEPTED
            if not accepted and not 0 < len(draft.text.strip()) <= a.COMMENT_LIMIT:
                raise WorkflowError("Укажите причину возврата на доработку.")
            if report.status != a.ACCEPTED:
                decision = {"Проверка": draft.action, "Проверил": data.viewer.name,
                            "Дата решения": today().isoformat(), "Замечание": "" if accepted else draft.text}
                _update_report(client, report, decision)
            if accepted and report.kind == a.FINAL:
                changes = {"Состояние": a.CLOSED}
                notice = "Итоговый отчёт принят. Поручение закрыто."
            else:
                pending = any(r.status == a.PENDING and r.id != report.id for r in data.by_task[task.id])
                changes = {a.PROGRESS: a.READY if pending else a.ACTIVE}
                notice = ("Промежуточный отчёт принят. Поручение остаётся в работе."
                          if accepted else "Отчёт возвращён исполнителю на доработку.")
        # DiTable updates two separate tables. Never close before a successful acceptance.
        try:
            if changes.get(a.PROGRESS) != task.progress:
                client.update_rows(a.TASKS, [{"row_id": task.id, "row": changes}])
        except Exception:
            if "Состояние" in changes:
                return "Отчёт принят. Закрытие не подтверждено. Откройте итоговый отчёт и проверьте поручение."
            return "Отчёт сохранён. Статус поручения в ДИТейбле обновить не удалось."
        return notice
