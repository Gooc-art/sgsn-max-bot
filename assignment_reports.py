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
import employee_registry

SCOPE = "Что сдаётся"
PERSONAL = "Личный отчёт"
SHARED = "Общий отчёт"
MATERIALS = "Материалы участника"
SCOPES = {PERSONAL, SHARED, MATERIALS}
PARTICIPANT_LINK = "Участник"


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
    participant_id: str = ""
    scope: str = ""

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
        a.one_link(row.get(PARTICIPANT_LINK)), a.text(row, SCOPE),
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
        report = self.reports[report_id]
        if not self.can_read_report(report):
            raise PermissionError
        return report

    def can_read_report(self, report: Report) -> bool:
        task = self.task(report.task_id)
        if self.viewer.service_manager or self.viewer.can_review(task):
            return True
        if self.viewer.is_closed_task_author(task) and report in final_summary(task, self.by_task[task.id]):
            return True
        if not task.participants:
            return self.viewer.can_edit(task)
        participant = task.participant(self.viewer.employee_id)
        return bool(participant and (
            report.participant_id == participant.id or report.scope == SHARED
            or task.mode == a.SHARED and task.reporter == self.viewer.employee_id and report.scope == MATERIALS
        ))

    def visible_reports(self, task_id: str) -> list[Report]:
        return [r for r in self.by_task[task_id] if self.can_read_report(r)]


def overview(client: ditable.Ditable, user_id: str) -> Overview:
    viewer, tasks = a.load(client, user_id)
    return read_overview(client, viewer, tasks)


def read_overview(client: ditable.Ditable, viewer: a.Viewer, tasks: list[a.Assignment]) -> Overview:
    grouped = {task.id: [] for task in tasks}
    by_id = {task.id: task for task in tasks}
    reports = {}
    if tasks:
        for row in client.list_rows(a.REPORTS):
            task_id = a.one_link(row.get("Поручение"))
            if task_id not in grouped or not a.ROW_ID.fullmatch(row["_id"]):
                continue
            report = parse_report(row, task_id)
            task = by_id[task_id]
            if task.mode or task.participants:
                if report.scope not in SCOPES or not any(
                        p.id == report.participant_id for p in (*task.participants, *task.former_participants)):
                    continue
            elif report.scope or report.participant_id:
                continue
            reports[report.id] = report
            grouped[task_id].append(report)
    for items in grouped.values():
        items.sort(key=lambda r: (r.status == a.ACCEPTED, r.due or "9999", r.id))
    return Overview(viewer, by_id, reports, grouped)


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
    participant_id: str = ""
    scope: str = ""


def report_scope(task: a.Assignment, person: a.Participant) -> str:
    if task.mode == a.SHARED:
        if not task.participant(task.reporter):
            raise WorkflowError("Назначьте сдающего общий отчёт из состава участников поручения.")
        return SHARED if person.employee_id == task.reporter else MATERIALS
    if task.mode == a.INDIVIDUAL:
        return MATERIALS if person.role == a.COEXECUTOR else PERSONAL
    raise WorkflowError("Выберите порядок сдачи в ДИТейбле.")


def describe_submission(data: Overview, task: a.Assignment, kind: str) -> tuple[Report | None, str, str]:
    if not data.viewer.can_edit(task) or task.state != a.ACTIVE:
        raise PermissionError
    if task.participant_conflict:
        raise WorkflowError("Проверьте состав участников, их роли и порядок сдачи в ДИТейбле.")
    person = task.participant(data.viewer.employee_id)
    if not person:
        return submission_target(data.by_task[task.id], kind), "", ""
    scope = report_scope(task, person)
    candidates = [r for r in data.by_task[task.id]
                  if r.participant_id == person.id and r.scope == scope]
    return submission_target(candidates, kind), person.id, scope


def begin(data: Overview, user_id: str, task_id: str, kind: str) -> Draft:
    task = data.task(task_id)
    report, person_id, scope = describe_submission(data, task, kind)
    return Draft(user_id, task.id, data.viewer.employee_id, kind,
                 report.id if report else "", report.version if report else "", participant_id=person_id, scope=scope)


def review(data: Overview, user_id: str, report_id: str, version: str, decision: str) -> Draft:
    report = data.report(report_id)
    task = data.task(report.task_id)
    if (task.draft or task.state != a.ACTIVE or task.participant_conflict or not data.viewer.can_review(task)
            or not data.viewer.name or decision not in {a.ACCEPTED, a.REVISION}
            or report.kind not in {a.INTERIM, a.FINAL}):
        raise PermissionError
    if task.participants:
        person = next((p for p in task.participants if p.id == report.participant_id), None)
        if person is None or report_scope(task, person) != report.scope:
            raise WorkflowError("Режим отчёта изменился. Проверьте назначение в ДИТейбле.")
    retry_close = report.kind == a.FINAL and decision == report.status == a.ACCEPTED
    if report.version != version or (report.status != a.PENDING and not retry_close):
        raise WorkflowError("Отчёт изменился. Откройте его заново перед проверкой.")
    return Draft(user_id, task.id, data.viewer.employee_id, decision, report.id, report.version,
                 participant_id=report.participant_id, scope=report.scope)


def _update_report(client: ditable.Ditable, report: Report, values: dict) -> None:
    client.update_rows(a.REPORTS, [{"row_id": report.id, "row": values}])
    # A successful HTTP response alone does not confirm a decision. Read it
    # back before changing the assignment, especially before closing it.
    saved = next((row for row in client.list_rows(a.REPORTS) if row["_id"] == report.id), None)
    if (not saved or a.one_link(saved.get("Поручение")) != report.task_id
            or a.text(saved, "Вид") != report.kind
            or a.one_link(saved.get(PARTICIPANT_LINK)) != report.participant_id
            or a.text(saved, SCOPE) != report.scope):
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
    if (expected.report_id, expected.version, expected.participant_id, expected.scope) != (
            draft.report_id, draft.version, draft.participant_id, draft.scope):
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
        if (current.employee_id, current.report_id, current.version, current.participant_id, current.scope) != (
                draft.employee_id, draft.report_id, draft.version, draft.participant_id, draft.scope):
            raise WorkflowError("За время загрузки поручение изменилось. Откройте его заново.")
        prior = data.report(draft.report_id).files if draft.report_id else ()
        values["Файлы"] = [*prior, attachment]
    if draft.report_id:
        # Keep the last reviewer's feedback visible during revision.
        _update_report(client, data.report(draft.report_id), values)
    else:
        values.update({"Название": f"{draft.action} отчёт · {task.title[:180]}", "Вид": draft.action})
        person = task.participant(draft.employee_id)
        due = task.interim_due if draft.action == a.INTERIM else ((person.due if person else "") or task.due)
        if due:
            values["Срок отчёта"] = due
        if person:
            values[SCOPE] = draft.scope
            client.append_linked_row(a.REPORTS, values, "Поручение", a.TASKS, task.id,
                                     additional_links=((PARTICIPANT_LINK, a.PARTICIPANTS, person.id),))
        else:
            client.append_linked_row(a.REPORTS, values, "Поручение", a.TASKS, task.id)
    return f"{draft.action} отчёт отправлен на проверку."


def ready_to_close(task: a.Assignment, reports: list[Report], accepted_id: str = "") -> bool:
    finals = {(r.participant_id, r.scope) for r in reports
              if r.kind == a.FINAL and (r.status == a.ACCEPTED or r.id == accepted_id)}
    if task.mode == a.SHARED:
        reporter = task.participant(task.reporter)
        return bool(reporter and (reporter.id, SHARED) in finals)
    if task.mode == a.INDIVIDUAL:
        required = {(p.id, PERSONAL) for p in task.required_participants()}
        return bool(required and required <= finals)
    return not task.participants and ("", "") in finals


def final_summary(task: a.Assignment, items: list[Report]) -> list[Report]:
    """Approved final reports and materials for the current assignment team."""
    if (task.state != a.CLOSED or not task.published or task.participant_conflict
            or not ready_to_close(task, items)):
        return []
    participants = {person.id: person for person in task.participants}
    approved = {}
    for item in sorted(items, key=lambda report: (report.decided, report.submitted, report.id)):
        if item.kind != a.FINAL or item.status != a.ACCEPTED or item.task_id != task.id:
            continue
        if participants:
            person = participants.get(item.participant_id)
            if person is None or item.scope != report_scope(task, person):
                continue
        elif item.participant_id or item.scope:
            continue
        approved[item.participant_id] = item
    return sorted(approved.values(), key=lambda item: (
        item.scope == MATERIALS, report_submitter(task, item).casefold(), item.id,
    ))


def report_submitter(task: a.Assignment, item: Report) -> str:
    return next((person.name for person in (*task.participants, *task.former_participants)
                 if person.id == item.participant_id), task.employee)


def _summary_schema(connection) -> None:
    connection.execute("""CREATE TABLE IF NOT EXISTS assignment_summary_ready (
        base TEXT NOT NULL, assignment TEXT NOT NULL, PRIMARY KEY(base, assignment))""")


def record_summary_ready(base: str, task_id: str) -> None:
    with employee_registry.database() as connection:
        _summary_schema(connection)
        connection.execute("INSERT OR IGNORE INTO assignment_summary_ready VALUES (?, ?)", (base, task_id))


def summary_ready_ids(base: str) -> set[str]:
    with employee_registry.database() as connection:
        _summary_schema(connection)
        return {row[0] for row in connection.execute(
            "SELECT assignment FROM assignment_summary_ready WHERE base = ?", (base,),
        )}


def update_participant(client: ditable.Ditable, person_id: str, status: str) -> None:
    if person_id:
        client.update_rows(a.PARTICIPANTS, [{"row_id": person_id, "row": {a.PARTICIPANT_STATUS: status}}])


def save(client: ditable.Ditable, user_id: str, draft: Draft, token: str) -> str:
    if draft.user_id != user_id:
        raise PermissionError
    with a.UPDATE_LOCK:
        data = overview(client, user_id)
        task = data.task(draft.task_id)
        if data.viewer.employee_id != draft.employee_id:
            raise PermissionError
        participant_status = ""
        if draft.action in {a.INTERIM, a.FINAL}:
            notice = _submit(client, data, draft, token)
            changes = {a.PROGRESS: a.READY}
            participant_status = a.PENDING
        else:
            expected = review(data, user_id, draft.report_id, draft.version, draft.action)
            if (task.id, draft.participant_id, draft.scope) != (expected.task_id, expected.participant_id, expected.scope):
                raise PermissionError
            report = data.report(draft.report_id)
            accepted = draft.action == a.ACCEPTED
            if not accepted and not 0 < len(draft.text.strip()) <= a.COMMENT_LIMIT:
                raise WorkflowError("Укажите причину возврата на доработку.")
            if report.status != a.ACCEPTED:
                decision = {"Проверка": draft.action, "Проверил": data.viewer.name,
                            "Дата решения": today().isoformat(), "Замечание": "" if accepted else draft.text}
                _update_report(client, report, decision)
            if accepted and report.kind == a.FINAL and ready_to_close(task, data.by_task[task.id], report.id):
                if task.participants:
                    fresh = overview(client, user_id)
                    current = fresh.task(task.id)
                    close = (current.state == a.ACTIVE and not current.participant_conflict
                             and fresh.viewer.can_review(current) and ready_to_close(current, fresh.by_task[task.id]))
                else:
                    close = True
                changes = {"Состояние": a.CLOSED} if close else {}
                notice = ("Итоговый отчёт принят. Поручение закрыто." if close
                          else "Отчёт принят. Состав поручения изменился, проверьте его перед закрытием.")
            else:
                pending = any(r.status == a.PENDING and r.id != report.id for r in data.by_task[task.id])
                changes = {a.PROGRESS: a.READY if pending else a.ACTIVE}
                notice = (f"{report.kind} отчёт принят. Поручение остаётся в работе."
                          if accepted else "Отчёт возвращён исполнителю на доработку.")
            if accepted:
                # An accepted interim report does not undo a completed final.
                prior = any(r.participant_id == report.participant_id and r.kind == a.FINAL and r.status == a.ACCEPTED
                            for r in data.by_task[task.id])
                participant_status = a.DONE if report.kind == a.FINAL or prior else a.ACTIVE
            else:
                participant_status = a.REVISION
        # DiTable updates two separate tables. Never close before a successful acceptance.
        try:
            if draft.participant_id:
                person = next(p for p in task.participants if p.id == draft.participant_id)
                if person.status != participant_status:
                    update_participant(client, draft.participant_id, participant_status)
            if changes and changes.get(a.PROGRESS) != task.progress:
                if changes.get("Состояние") == a.CLOSED and task.published:
                    # Record the notification intent before the remote write. The
                    # worker still checks the closed state and approvals before sending.
                    record_summary_ready(client.base_uuid, task.id)
                client.update_rows(a.TASKS, [{"row_id": task.id, "row": changes}])
        except Exception:
            if "Состояние" in changes:
                return "Отчёт принят. Закрытие не подтверждено. Откройте итоговый отчёт и проверьте поручение."
            return "Отчёт сохранён. Статус поручения в ДИТейбле обновить не удалось."
        return notice
