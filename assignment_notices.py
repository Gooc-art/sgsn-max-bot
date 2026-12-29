"""Private MAX notifications derived from published DiTable assignments."""

from __future__ import annotations

import hashlib
import re
import time
import urllib.error
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta

import assignment_reports as reports
import assignments as a
import ditable
import employee_registry


OPEN = re.compile(r"assignment_notice:(task|report|summary):([A-Za-z0-9_-]{1,48})")
OPEN_LIST = "assignment_notice:list"
REMINDER_LABELS = {7: "Через 7 дней", 3: "Через 3 дня", 2: "Через 2 дня", 1: "Завтра"}
STATUS_LABELS = {
    "pending": "Ожидает отправки", "sent": "MAX принял сообщение", "failed": "MAX отклонил сообщение",
    "unknown": "Доставка не подтверждена", "blocked": "Нет доступа в MAX",
}


@dataclass(frozen=True)
class Notice:
    key: str
    task_id: str
    employee_id: str
    text: str
    action: str
    button: str
    revision: str = ""
    due: str = ""

    def signature(self) -> str:
        if self.key.startswith(("digest:", "summary:")):
            return self.key
        value = "\n".join((self.text, self.action, self.revision))
        return hashlib.sha256(value.encode()).hexdigest() + (":" + self.due if self.due else "")


def open_action(payload: str) -> str:
    if payload == OPEN_LIST:
        return "assignments"
    match = OPEN.fullmatch(payload)
    return f"assignments:{match[1]}:{match[2]}" if match else ""


def _schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS assignment_notices (
        base TEXT NOT NULL, notice TEXT NOT NULL, employee TEXT NOT NULL, user_id TEXT NOT NULL,
        signature TEXT NOT NULL, state TEXT NOT NULL, attempt INTEGER NOT NULL,
        PRIMARY KEY(base, notice))""")


def recover() -> None:
    with employee_registry.database() as db:
        _schema(db)
        db.execute("UPDATE assignment_notices SET state='unknown' WHERE state='sending'")


def claim(base: str, notice: Notice, user_id: str, now: int) -> tuple[bool, bool, str]:
    """Claim the current change before sending it. No retry after an ambiguous send."""
    signature = notice.signature()
    with employee_registry.database() as db:
        _schema(db)
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT user_id, signature, state, attempt FROM assignment_notices WHERE base=? AND notice=?",
            (base, notice.key),
        ).fetchone()
        if row and notice.key.startswith("summary:") and row[2] not in {"pending", "blocked"}:
            return False, False, ""
        same_recipient = bool(row and row[0] == user_id)
        same = same_recipient and row[1] == signature
        if same and (row[2] not in {"pending", "blocked"} or row[3] > now):
            return False, False, ""
        db.execute("""INSERT INTO assignment_notices VALUES (?, ?, ?, ?, ?, 'sending', ?)
                      ON CONFLICT(base, notice) DO UPDATE SET employee=excluded.employee,
                      user_id=excluded.user_id, signature=excluded.signature, state='sending', attempt=excluded.attempt""",
                   (base, notice.key, notice.employee_id, user_id, signature, now))
        changed = bool(same_recipient and row[2] == "sent")
        old_due = row[1].partition(":")[2] if changed and notice.due else ""
        return True, changed, old_due


def complete(base: str, notice: Notice, state: str, next_attempt: int = 0) -> None:
    with employee_registry.database() as db:
        _schema(db)
        db.execute("""UPDATE assignment_notices SET state=?, attempt=?
                      WHERE base=? AND notice=? AND signature=? AND state='sending'""",
                   (state, next_attempt, base, notice.key, notice.signature()))


def recorded(base: str, prefix: str) -> list:
    with employee_registry.database() as db:
        _schema(db)
        return db.execute(
            "SELECT notice, employee, user_id, state FROM assignment_notices WHERE base=? AND notice LIKE ?",
            (base, prefix + "%"),
        ).fetchall()


def delivery_label(base: str, task_id: str, employee_id: str, user_id: str) -> str:
    if not re.fullmatch(r"[1-9][0-9]{0,18}", user_id):
        return "MAX ID не привязан"
    key = f"assignment:{task_id}:{employee_id}"
    row = next((row for row in recorded(base, f"assignment:{task_id}:") if row[0] == key), None)
    if row and row[2] == user_id:
        return STATUS_LABELS.get(row[3], "Ожидает отправки")
    return "Ожидает отправки"


def block_unavailable(base: str, notice: Notice, user_id: str) -> None:
    if not notice.key.startswith("assignment:"):
        return
    with employee_registry.database() as db:
        _schema(db)
        db.execute("""INSERT INTO assignment_notices VALUES (?, ?, ?, ?, ?, 'blocked', 0)
                      ON CONFLICT(base, notice) DO UPDATE SET employee=excluded.employee,
                      user_id=excluded.user_id, signature=excluded.signature, state='blocked', attempt=0
                      WHERE assignment_notices.state IN ('blocked','pending') OR assignment_notices.user_id != excluded.user_id""",
                   (base, notice.key, notice.employee_id, user_id, notice.signature()))


def _people(task: a.Assignment):
    if task.participants:
        return task.participants
    if task.employee_id:
        return (a.Participant("", task.employee_id, task.employee, task.unit,
                              "Исполнитель", task.due, a.ACTIVE, "", ""),)
    return ()


def _assignment(task: a.Assignment, person: a.Participant) -> Notice:
    title = f"Новое поручение\n{task.title[:250]}\nВаша роль — {person.role}"
    instructions = person.responsibility or task.full_text or task.expected
    if instructions:
        title += "\nЧто сделать — " + instructions[:450]
    due = person.due or task.due
    title += "\nВаш срок — " + a.format_day(due)
    if task.mode == a.SHARED:
        title += "\nСдайте общий отчёт." if task.reporter == person.employee_id else "\nПередайте материалы по своей части."
    return Notice(f"assignment:{task.id}:{person.employee_id}", task.id, person.employee_id,
                  title, f"assignment_notice:task:{task.id}", "Открыть поручение", due=due)


def _report_row(row: dict, task: a.Assignment):
    report = reports.parse_report(row, task.id)
    if task.participants:
        person = next((p for p in task.participants if p.id == report.participant_id), None)
        if not person or report.scope not in reports.SCOPES:
            return None
        return report, person.employee_id
    if task.employee_id and not report.participant_id and not report.scope:
        return report, task.employee_id
    return None


def collect(client: ditable.Ditable, admitted: set[str], now: datetime) -> tuple[list[Notice], dict[str, str]]:
    staff = {row["_id"]: row for row in client.list_rows(a.EMPLOYEES)}
    units = {row["_id"]: a.text(row, "Название") for row in client.list_rows(a.UNITS)}
    ids = {key: a.text(row, a.MAX_ID) for key, row in staff.items()}
    duplicates = Counter(ids.values())
    users = {key: value for key, value in ids.items()
             if re.fullmatch(r"[1-9][0-9]{0,18}", value) and duplicates[value] == 1}
    viewers = {key: a.make_viewer(staff[key], units, uid) for key, uid in users.items() if uid in admitted}
    tasks = {task.id: task for task in a.load_tasks(client, staff, units) if task.published}
    active = {key: task for key, task in tasks.items() if task.state == a.ACTIVE and not a.publication_error(task)}
    if not tasks:
        return [], users

    notices = []
    waiting = defaultdict(list)
    report_groups = defaultdict(list)
    candidates = reports.summary_ready_ids(client.base_uuid)
    for row in client.list_rows(a.REPORTS):
        task = tasks.get(a.one_link(row.get("Поручение")))
        if not task or not a.ROW_ID.fullmatch(row["_id"]):
            continue
        parsed = _report_row(row, task)
        if not parsed:
            continue
        report, author = parsed
        waiting[(task.id, author)].append(report)
        if task.id in candidates:
            report_groups[task.id].append(report)
        if report.status == a.PENDING and task.id in active:
            eligible = sorted((viewer for viewer in viewers.values() if viewer.can_review(task)),
                              key=lambda viewer: (viewer.service_manager, viewer.employee_id))
            if task.reviewer:
                eligible = [viewer for viewer in eligible if viewer.employee_id == task.reviewer]
            for viewer in eligible if len(eligible) == 1 else ():
                notices.append(Notice(
                    f"review:{report.id}:{viewer.employee_id}", task.id, viewer.employee_id,
                    f"Отчёт на проверке\n{task.title[:250]}\n{report.kind} отчёт",
                    f"assignment_notice:report:{report.id}", "Проверить отчёт", report.version,
                ))
        elif report.status in {a.REVISION, a.ACCEPTED} and task.state in {a.ACTIVE, a.CLOSED}:
            label = "Отчёт возвращён на доработку" if report.status == a.REVISION else "Отчёт принят"
            note = f"\nЗамечание — {report.remark[:400]}" if report.status == a.REVISION and report.remark else ""
            if task.state != a.CLOSED or report.status == a.REVISION:
                notices.append(Notice(f"decision:{report.id}:{author}", task.id, author,
                                      f"{label}\n{task.title[:250]}{note}",
                                      f"assignment_notice:report:{report.id}", "Открыть отчёт", report.version))

    # Additional notifications are derived only for people who received the original assignment.
    previous = recorded(client.base_uuid, "assignment:")
    recipients = defaultdict(dict)
    for key, employee_id, user_id, state in previous:
        _, task_id, _ = key.split(":")
        if state == "sent" and users.get(employee_id) == user_id:
            recipients[task_id][employee_id] = user_id

    digest = defaultdict(list)
    local_now = now.astimezone(a.TIMEZONE) if now.tzinfo else now
    today = local_now.date()
    digest_window = 9 <= local_now.hour < 12
    target_days = {(today + timedelta(days=days)).isoformat(): label
                   for days, label in REMINDER_LABELS.items()}
    if today.weekday() < 5:
        target_days[today.isoformat()] = "Сегодня"
        for days in range(1, 4 if today.weekday() == 0 else 2):
            target_days[(today - timedelta(days=days)).isoformat()] = "Просрочено"
    for task in tasks.values():
        members = {p.employee_id: p for p in _people(task)}
        if task.id in active:
            notices.extend(_assignment(task, person) for person in members.values())
        summary = reports.final_summary(task, report_groups[task.id]) if task.id in candidates else []
        send_summary = bool(summary and not task.author_invalid and task.author in viewers)
        if send_summary:
            total = sum(item.scope != reports.MATERIALS for item in summary)
            materials = len(summary) - total
            lines = ["Итоговая сводка · поручение закрыто", task.title[:250], f"Принято итоговых отчётов — {total}"]
            if materials:
                lines.append(f"Принято материалов — {materials}")
            for item in summary[:8]:
                name = reports.report_submitter(task, item)[:100]
                result = " ".join(item.result.split())[:120]
                lines.append(f"• {name}" + (f" — {result}" if result else " · принято"))
            if len(summary) > 8:
                lines.append("Остальные результаты — в карточке сводки.")
            notices.append(Notice(f"summary:{task.id}", task.id, task.author, "\n".join(lines),
                                  f"assignment_notice:summary:{task.id}", "Открыть итоговую сводку"))
        for employee_id in recipients[task.id]:
            if task.state == a.CANCELLED or employee_id not in members:
                notices.append(Notice(f"removed:{task.id}:{employee_id}", task.id, employee_id,
                                      "Назначение отменено.\n" + task.title[:250], OPEN_LIST, "Мои поручения"))
            elif task.state == a.CLOSED and not (send_summary and employee_id == task.author):
                notices.append(Notice(f"closed:{task.id}:{employee_id}", task.id, employee_id,
                                      "Поручение закрыто.\n" + task.title[:250],
                                      f"assignment_notice:task:{task.id}", "Открыть поручение"))
        if digest_window and task.id in active:
            for person in members.values():
                reports_for_person = waiting[(task.id, person.employee_id)]
                relevant = defaultdict(set)
                for report in reports_for_person:
                    if report.due and report.status in {a.WAITING, a.REVISION}:
                        relevant[report.due].add(
                            "промежуточный отчёт" if report.kind == a.INTERIM else "итоговый отчёт"
                        )
                if (task.interim_due and person.status in {a.ACTIVE, a.REVISION}
                        and not any(r.kind in {a.INTERIM, a.FINAL} for r in reports_for_person)
                        and (task.reporter == person.employee_id if task.mode == a.SHARED else person.role != a.COEXECUTOR)):
                    relevant[task.interim_due].add("промежуточный отчёт")
                if (person.status in {a.ACTIVE, a.REVISION}
                        and not any(r.kind == a.FINAL and r.status in {a.PENDING, a.ACCEPTED}
                                    for r in reports_for_person)):
                    relevant[person.due or task.due].add("поручение")
                for due, kinds in relevant.items():
                    if due in target_days:
                        title = task.title[:100]
                        kind = ", ".join(sorted(kinds))
                        label = target_days[due]
                        line = f"• {label} · {a.format_day(due)} — {title} ({kind})"
                        digest[person.employee_id].append((due, line))
    for person, items in digest.items():
        key = f"digest:{today.isoformat()}:{person}"
        lines = [text for _, text in sorted(items)]
        message = "Сроки поручений"
        for index, line in enumerate(lines):
            if len(message) + len(line) > 3700:
                message += f"\nЕщё сроков — {len(lines) - index}"
                break
            message += "\n" + line
        notices.append(Notice(key, "", person, message, OPEN_LIST, "Мои поручения"))
    return notices, users


def remember_message(base: str, user_id: str, notice: Notice, mid: str) -> str:
    """Replace the message for one report, assignment or digest in one personal chat."""
    slot = (OPEN_LIST if notice.key.startswith("digest:") else notice.action
            if notice.action != OPEN_LIST else f"assignment_notice:task:{notice.task_id}")
    with employee_registry.database() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS assignment_notice_messages (
            base TEXT NOT NULL, user_id TEXT NOT NULL, slot TEXT NOT NULL, mid TEXT NOT NULL,
            PRIMARY KEY(base, user_id, slot))""")
        db.execute("BEGIN IMMEDIATE")
        old = db.execute("SELECT mid FROM assignment_notice_messages WHERE base=? AND user_id=? AND slot=?",
                         (base, user_id, slot)).fetchone()
        db.execute("""INSERT INTO assignment_notice_messages VALUES (?, ?, ?, ?)
                      ON CONFLICT(base, user_id, slot) DO UPDATE SET mid=excluded.mid""",
                   (base, user_id, slot, mid))
    return old[0] if old and old[0] != mid else ""


def deliver(client: ditable.Ditable, admitted: set[str], still_allowed, send,
            now: datetime | None = None, *, on_sent=None) -> None:
    notices, users = collect(client, admitted, now or datetime.now(a.TIMEZONE))
    for notice in notices:
        user_id = users.get(notice.employee_id)
        if not user_id:
            continue
        if not still_allowed({"user_id": user_id}):
            block_unavailable(client.base_uuid, notice, user_id)
            continue
        ok, changed, old_due = claim(client.base_uuid, notice, user_id, int(time.time()))
        if not ok:
            continue
        text = notice.text.replace("Новое поручение", "Поручение изменилось", 1) if changed else notice.text
        if old_due and old_due != notice.due:
            text += "\nПрежний срок — " + a.format_day(old_due)
        try:
            response = send({"user_id": user_id}, text, [[(notice.button, notice.action)]])
            accepted = response.get("message") or response.get("message_id") or response.get("mid")
            state = "sent" if response.get("success") is not False and accepted else "unknown"
            complete(client.base_uuid, notice, state)
        except urllib.error.HTTPError as error:
            if error.code == 429:
                complete(client.base_uuid, notice, "pending", int(time.time()) + 120)
            else:
                complete(client.base_uuid, notice, "failed" if 400 <= error.code < 500 else "unknown")
        except Exception:
            complete(client.base_uuid, notice, "unknown")
        else:
            if state == "sent" and on_sent:
                on_sent(client.base_uuid, user_id, notice, response)
