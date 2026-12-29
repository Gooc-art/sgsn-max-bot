"""MAX buttons and private drafts for the assignment control section."""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass, replace
from datetime import timedelta

import assignment_creation as creation
import assignment_files as files
import assignment_notices as notices
import assignment_reports as reports
import assignments as a
import ditable


Pending = str | creation.Draft | reports.Draft
Rows = list[list[tuple[str, str]]]
Response = tuple[str, Rows, Pending]
HOME = "assignment_control"
PAGE_SIZE = 6
TEXT_PAGE_SIZE = 3500
FILTERS = {
    "mine": "📌 Мои поручения", "team": "👥 Все доступные поручения",
    "soon": "📅 Ближайшие сроки", "late": "🔴 Просрочено",
    "pending": "🔎 На проверке", "revision": "↩️ На доработке", "archive": "🗂 Архив",
}


@dataclass(frozen=True)
class Request:
    action: str
    text: str
    pending: Pending = ""
    attachments: tuple[dict, ...] = ()
    notice_message_id: str = ""


def back(action: str = HOME) -> list[tuple[str, str]]:
    return [("⬅️ Назад", action), ("🏠 Главное меню", "main")]


def control_buttons(user_id: str = "") -> Rows:
    buttons = [[(FILTERS["mine"], "assignments")]]
    if any(a.manager_roles(user_id)) or a.secretary_role(user_id):
        buttons += [[("➕ Дать поручение", creation.START)], [(FILTERS["team"], "assignments:team")]]
    buttons += [
        [(FILTERS["soon"], "assignments:soon")],
        [(FILTERS["late"], "assignments:late")],
        [(FILTERS["pending"], "assignments:pending")],
        [(FILTERS["revision"], "assignments:revision")],
        [(FILTERS["archive"], "assignments:archive")],
        [("📊 Дашборд поручений", "assignments:dashboard")],
        [("🏠 Главное меню", "main")],
    ]
    return buttons


def _page(items: list, page: int, prefix: str, label) -> Rows:
    last = max(0, (len(items) - 1) // PAGE_SIZE)
    page = max(0, min(page, last))
    rows = [[label(item)] for item in items[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]]
    if last:
        rows.append([(f"{arrow} {i + 1}/{last + 1}", f"{prefix}:{i}")
                     for arrow, i in [("←", page - 1), ("→", page + 1)] if 0 <= i <= last])
    return rows


def task_list(data: reports.Overview, category: str, page: int) -> Response:
    day = reports.today()
    until = (day + timedelta(days=6)).isoformat()
    items = []
    for task in data.tasks.values():
        if task.draft and category not in {"team", "archive"}:
            continue
        linked = data.visible_reports(task.id)
        people = task.participants if data.viewer.can_review(task) or data.viewer.service_manager else (
            (person,) if (person := task.participant(data.viewer.employee_id)) else ()
        )
        dates = [(r.due, "отчёт") for r in linked if r.due and r.status in {a.WAITING, a.REVISION}]
        if data.viewer.can_edit(task):
            own = task.participant(data.viewer.employee_id)
            final_submitted = any(r.kind == a.FINAL and r.status in {a.PENDING, a.ACCEPTED}
                                  and (not own or r.participant_id == own.id) for r in linked)
            if not final_submitted:
                dates.append(((own.due if own else "") or task.due, "личный срок" if own and own.due else ""))
        else:
            dates.append((task.due, ""))
            dates.extend((p.due, "личный срок") for p in people if p.status in {a.ACTIVE, a.REVISION})
        due, due_label = min(((d, label) for d, label in dates if d), default=("", ""))
        if category == "archive":
            if task.state == a.ACTIVE:
                continue
        elif task.state != a.ACTIVE:
            continue
        elif category == "mine" and not data.viewer.can_edit(task):
            continue
        elif category == "late" and not (due and due < day.isoformat()):
            continue
        elif category == "soon":
            due, due_label = min(((d, label) for d, label in dates if day.isoformat() <= d <= until), default=("", ""))
            if not due:
                continue
        elif category == "pending" and not any(r.status == a.PENDING for r in linked):
            continue
        elif category == "revision" and not any(r.status == a.REVISION for r in linked):
            continue
        if category == "archive":
            label = task.state
        elif category in ("revision", "pending"):
            label = task.employee if not data.viewer.can_edit(task) else "Отчёт"
        else:
            label = ("🔴 " if due and due < day.isoformat() else "") + a.format_day(due)
            if due and due_label:
                label += " · " + due_label
        if task.draft:
            label = "Не опубликовано · " + label
        items.append((due or "9999", (f"{label} · {task.title}"[:95], f"assignments:task:{task.id}")))
    items.sort(key=lambda i: i[0])
    rows = _page(items, page, f"assignments:{category}", lambda i: i[1])
    title = FILTERS[category] + (" · 7 дней" if category == "soon" else "")
    return title + (f" · {len(items)}" if items else "\nЗдесь пока нет поручений."), [*rows, back()], ""


def dashboard(data: reports.Overview) -> Response:
    day = reports.today()
    tasks = [task for task in data.tasks.values() if not task.draft]
    active = [t for t in tasks if t.state == a.ACTIVE]
    current = [r for t in active for r in data.visible_reports(t.id)]
    overdue = [r for r in current if r.kind == a.INTERIM and r.overdue(day)]
    participants = [p for task in active for p in task.participants
                    if data.viewer.can_review(task) or data.viewer.service_manager or p.employee_id == data.viewer.employee_id]
    late_parts = sum(bool(person.due) and person.due < day.isoformat() and person.status in {a.ACTIVE, a.REVISION}
                     for person in participants)
    heading = "Все доступные поручения" if data.viewer.manager or data.viewer.service_manager else "Мои поручения"
    lines = [
        f"📊 {heading} · {day:%d.%m.%Y}", "",
        f"В работе — {len(active)}", f"🔴 Срок поручения прошёл — {sum(t.overdue(day) for t in active)}",
        f"Закрыто — {sum(t.state == a.CLOSED for t in tasks)}", "",
        "Отчёты по активным поручениям",
        f"🔴 Просрочено промежуточных — {len(overdue)}",
        f"🔴 Просрочено личных сроков — {late_parts}",
        f"На проверке — {sum(r.status == a.PENDING for r in current)}",
        f"На доработке — {sum(r.status == a.REVISION for r in current)}",
    ]
    rows = [[(FILTERS[k], f"assignments:{k}")] for k in ("late", "pending", "revision")]
    return "\n".join(lines), [*rows, [("🔄 Обновить", "assignments:dashboard")], back()], ""


def detail(data: reports.Overview, task_id: str, page: int = 0) -> Response:
    task = data.task(task_id)
    linked = data.visible_reports(task.id)
    active = task.state == a.ACTIVE
    lines = [task.title[:300]]
    if task.draft:
        lines.append("Не опубликовано в MAX")
    if active and data.viewer.can_edit(task):
        own = task.participant(data.viewer.employee_id)
        current = [r for r in linked if not own or r.participant_id == own.id]
        if any(r.status == a.REVISION for r in current):
            next_action = "Доработайте отчёт"
        elif any(r.kind == a.FINAL and r.status == a.PENDING for r in current):
            next_action = "Отчёт на проверке"
        elif any(r.kind == a.FINAL and r.status == a.ACCEPTED for r in current):
            next_action = "Ваша часть принята"
        elif task.mode == a.SHARED:
            next_action = "Сдайте общий отчёт" if task.reporter == data.viewer.employee_id else "Передайте материалы по своей части"
        else:
            next_action = "Выполните поручение и сдайте отчёт"
        lines += [f"Ваше действие — {next_action}", f"Ваш срок — {a.format_day((own.due if own else '') or task.due)}"]
    if task.participants:
        lines += [task.mode or "Укажите порядок сдачи", "Участники"]
        for person in task.participants[:10]:
            label = f"{person.name[:60]} · {person.role} · {person.status}"
            if person.employee_id == task.reporter and task.mode == a.SHARED:
                label += " · сдаёт общий отчёт"
            if person.due:
                label += " · " + a.format_day(person.due)
            lines.append(label)
        if len(task.participants) > 10:
            lines.append(f"Всего участников — {len(task.participants)}")
        person = task.participant(data.viewer.employee_id)
        if person:
            lines.append(f"Ваша роль — {person.role}")
            if person.responsibility:
                lines.append(f"Что сделать — {person.responsibility[:400]}")
            if person.comment:
                lines.append(f"Ваш комментарий — {person.comment[:400]}")
    else:
        lines.append(f"Исполнитель — {task.employee[:150]}")
    if task.issued:
        lines.append(f"Поставлено {a.format_day(task.issued)}")
    status = task.state
    if active and any(r.status == a.PENDING for r in linked):
        status = "Отчёт на проверке"
    elif active and any(r.status == a.REVISION for r in linked):
        status = "Требуется доработка"
    lines += [f"Общий срок — {a.format_day(task.due)}", f"Состояние — {status}"]
    if task.interim_due:
        lines.append(f"Промежуточный отчёт до {a.format_day(task.interim_due)}")
    description_index = len(lines)
    if task.expected:
        lines.append(f"\nОжидаемый результат\n{task.expected[:900 if task.participants else 1500]}")
    if task.comment:
        lines.append(f"\nКомментарий исполнителя\n{task.comment[:a.COMMENT_LIMIT]}")
    rows = []
    if active and data.viewer.can_publish(task):
        if not task.published:
            rows.append([("📨 Опубликовать", f"assignments:publish:{task.id}")])
        else:
            rows.append([("📬 Доставка в MAX", f"assignments:delivery:{task.id}")])
    if active and data.viewer.can_edit(task):
        for kind, action, title in [(a.INTERIM, "interim", "📝 Исполнить промежуточно"),
                                    (a.FINAL, "final", "✅ Исполнить поручение")]:
            try:
                target, _, scope = reports.describe_submission(data, task, kind)
            except reports.WorkflowError as error:
                if task.participant_conflict or task.mode == a.SHARED and not task.participant(task.reporter):
                    lines.append(str(error))
                    break
                continue
            if scope == reports.MATERIALS:
                title = "📎 Передать материалы" if kind == a.FINAL else "📝 Сообщить о ходе работы"
            elif scope == reports.SHARED:
                title = "✅ Сдать общий отчёт" if kind == a.FINAL else "📝 Сдать общий промежуточный отчёт"
            if target and target.status == a.REVISION:
                title = f"✏️ Доработать {kind.lower()} отчёт"
            rows.append([(title, f"assignments:{action}:{task.id}")])
        rows.append([("💬 Оставить комментарий", f"assignments:comment:{task.id}")])
    if data.viewer.is_closed_task_author(task) and reports.final_summary(task, data.by_task[task.id]):
        rows.append([("📋 Итоговая сводка", f"assignments:summary:{task.id}")])
    if linked:
        lines.append(f"\nОтчёты · {len(linked)}. Выберите отчёт для просмотра.")
        def label(r: reports.Report):
            prefix = "🔴 " if active and r.overdue(reports.today()) else ""
            stamp = r.due if r.status in {a.REVISION, a.WAITING} else r.submitted
            suffix = " · " + a.format_day(stamp) if stamp else ""
            return (f"{prefix}{r.kind} · {r.status}{suffix}"[:95], f"assignments:report:{r.id}")
        rows.extend(_page(linked, page, f"assignments:task:{task.id}", label))
    if task.full_text:
        heading = f"\n{a.FULL_TEXT}\n"
        available = 4000 - len("\n".join(lines)) - len(heading) - 1
        if len(task.full_text) <= available:
            lines.insert(description_index, heading + task.full_text)
        else:
            if available > 50:
                lines.insert(description_index, heading + task.full_text[:available - 1] + "…")
            rows.insert(0, [("📖 Полный текст поручения", f"assignments:text:{task.id}:0")])
    rows.append(back("assignments" if data.viewer.can_edit(task) else "assignments:team"))
    return "\n".join(lines), rows, ""


def full_text(task: a.Assignment, page: int) -> Response:
    last = max(0, (len(task.full_text) - 1) // TEXT_PAGE_SIZE)
    page = min(page, last)
    start = page * TEXT_PAGE_SIZE
    title = f"{task.title[:300]} · {page + 1}/{last + 1}"
    rows = []
    if last:
        rows.append([(arrow, f"assignments:text:{task.id}:{i}")
                     for arrow, i in [("←", page - 1), ("→", page + 1)] if 0 <= i <= last])
    return title + "\n\n" + task.full_text[start:start + TEXT_PAGE_SIZE], [*rows, back(f"assignments:task:{task.id}")], ""


def summary_card(data: reports.Overview, task_id: str, page: int = 0) -> Response:
    task = data.task(task_id)
    if not data.viewer.is_closed_task_author(task):
        raise PermissionError
    items = reports.final_summary(task, data.by_task[task.id])
    if not items:
        raise reports.WorkflowError("Принятая итоговая сводка пока недоступна.")
    start = min(page, (len(items) - 1) // PAGE_SIZE) * PAGE_SIZE
    required = sum(item.scope != reports.MATERIALS for item in items)
    lines = ["Итоговая сводка · поручение закрыто", task.title[:250], f"Принято итоговых отчётов — {required}"]
    if len(items) != required:
        lines.append(f"Принято материалов — {len(items) - required}")
    for item in items[start:start + PAGE_SIZE]:
        name = reports.report_submitter(task, item)[:100]
        kind = item.scope or "Итоговый отчёт"
        text = " ".join(item.result.split())
        lines += [f"\n{name} · {kind.lower()}"]
        if text:
            lines.append(text[:300] + ("…" if len(text) > 300 else ""))
        if item.reviewer:
            lines.append(f"Принял(а) {item.reviewer[:100]} · {a.format_day(item.decided)}")
    rows = _page(items, page, f"assignments:summary:{task.id}", lambda item: (
        f"📄 {reports.report_submitter(task, item)}"[:95], f"assignments:report:{item.id}",
    ))
    return "\n".join(lines), [*rows, [("Открыть поручение", f"assignments:task:{task.id}")], back("assignments:archive")], ""


def report_card(data: reports.Overview, report_id: str) -> Response:
    r = data.report(report_id)
    task = data.task(r.task_id)
    submitter = reports.report_submitter(task, r)
    lines = [task.title[:240], f"{r.kind} отчёт · {r.status}", f"Сдал(а) — {submitter[:120]}"]
    if r.scope:
        lines.append(r.scope)
    for title, day in [("Срок отчёта", r.due), ("Сдан", r.submitted)]:
        if day:
            lines.append(f"{title} — {a.format_day(day)}")
    if r.result:
        lines.append("\n" + r.result[:a.COMMENT_LIMIT])
    if r.reviewer:
        lines.append(f"\nПроверил(а) {r.reviewer[:120]} · {a.format_day(r.decided)}")
    if r.remark:
        lines.append(f"Замечание — {r.remark[:a.COMMENT_LIMIT]}")
    rows = []
    if r.url:
        rows.append([("📎 Открыть документ РСЭД", r.url)])
    for item in r.files[-4:]:
        url = item.get("url")
        if (isinstance(url, str) and reports.document_url(url)
                and url.startswith(ditable.ORIGIN + "/workspace/") and "/asset/" in url):
            rows.append([(f"📄 {str(item.get('name') or 'Документ')[:80]}", url)])
    if r.files:
        lines.append(f"Файлов в ДИТейбле — {len(r.files)}")
    current_report = not r.participant_id or any(person.id == r.participant_id for person in task.participants)
    if task.state == a.ACTIVE and current_report and not task.participant_conflict and data.viewer.can_review(task):
        if r.status == a.PENDING and r.kind in {a.INTERIM, a.FINAL}:
            rows += [[("✅ Принять", f"assignments:accept:{r.id}:{r.version}")],
                     [("↩️ Вернуть на доработку", f"assignments:return:{r.id}:{r.version}")]]
        elif r.kind == a.FINAL and r.status == a.ACCEPTED and reports.ready_to_close(task, data.by_task[task.id]):
            rows.append([("✅ Закрыть поручение", f"assignments:accept:{r.id}:{r.version}")])
    back_action = f"assignments:task:{task.id}"
    if data.viewer.is_closed_task_author(task) and reports.final_summary(task, data.by_task[task.id]):
        back_action = f"assignments:summary:{task.id}"
    return "\n".join(lines), [*rows, back(back_action)], ""


def _preview(draft: reports.Draft, notice: str = "") -> Response:
    rows = []
    if draft.action == a.ACCEPTED:
        prompt, button = "Подтвердите приёмку.", "✅ Подтвердить"
    elif draft.action == a.REVISION:
        prompt, button = "Укажите причину возврата одним сообщением.", "↩️ Вернуть на доработку"
    else:
        prompt = f"{draft.action} отчёт. Опишите результат одним сообщением до {a.COMMENT_LIMIT} символов."
        button = "📨 Отправить на проверку"
    if draft.text or draft.action == a.ACCEPTED:
        if draft.action in {a.INTERIM, a.FINAL}:
            prompt = (f"{draft.action} отчёт\n\n{draft.text}\n\nМожно добавить ссылку РСЭД или один файл "
                      "до 10 МБ (PDF, Word, Excel, PowerPoint, OpenDocument) отдельным сообщением.")
            if draft.url:
                prompt += "\nРСЭД — " + draft.url
            if draft.file:
                prompt += "\nФайл — " + files.validate(draft.file)
        elif draft.action == a.REVISION:
            prompt = "Причина возврата\n\n" + draft.text
        rows.append([(button, f"assignments:confirm:{draft.nonce}")])
    rows.append([("Отмена", f"assignments:task:{draft.task_id}")])
    return (notice + "\n\n" if notice else "") + prompt, rows, draft


def draft_step(client: ditable.Ditable, user_id: str, choice: Request, token: str) -> Response:
    draft = choice.pending
    if not isinstance(draft, reports.Draft) or draft.user_id != user_id:
        raise PermissionError
    if choice.action == f"assignments:confirm:{draft.nonce}":
        try:
            notice = reports.save(client, user_id, draft, token)
        except files.FileError as error:
            return _preview(replace(draft, file=None), str(error))
        return notice, [[("📌 Открыть поручение", f"assignments:task:{draft.task_id}")], back()], ""
    if choice.action != "assignments:input" or draft.action == a.ACCEPTED:
        return _preview(draft, "Воспользуйтесь кнопкой подтверждения.")
    text = choice.text.strip()
    if choice.attachments:
        if draft.action == a.REVISION or len(choice.attachments) != 1:
            return _preview(draft, "Для отчёта можно приложить один документ.")
        try:
            files.validate(choice.attachments[0])
        except files.FileError as error:
            return _preview(draft, str(error))
        draft = replace(draft, file=choice.attachments[0])
    if text.startswith(("http://", "https://")) and draft.action != a.REVISION:
        if not reports.document_url(text):
            return _preview(draft, "Пришлите полную ссылку HTTPS без пробелов.")
        draft = replace(draft, url=text)
    elif text:
        if len(text) > a.COMMENT_LIMIT:
            return _preview(draft, f"Сократите сообщение до {a.COMMENT_LIMIT} символов.")
        draft = replace(draft, text=text)
    return _preview(replace(draft, nonce=secrets.token_hex(12)))


def response(client: ditable.Ditable, user_id: str, choice: Request, token: str) -> Response:
    parts = choice.action.split(":")
    op = parts[1] if len(parts) > 1 else "mine"
    row_id = parts[2] if len(parts) >= 3 else ""
    if op == "new":
        draft = choice.pending if isinstance(choice.pending, creation.Draft) else None
        message, rows, next_draft = creation.response(client, user_id, choice.action, choice.text, draft)
        return message, rows, next_draft or ""
    if op in {"input", "confirm"}:
        return draft_step(client, user_id, choice, token)
    if op == "save":
        a.change(client, user_id, row_id, a.COMMENT, choice.text)
        return "Сохранено в ДИТейбле.", [[("Открыть поручение", f"assignments:task:{row_id}")], back()], ""
    data = reports.overview(client, user_id)
    if op == "publish":
        with a.UPDATE_LOCK:
            fresh = reports.overview(client, user_id)
            task = fresh.task(row_id)
            if not fresh.viewer.can_publish(task) or task.state != a.ACTIVE:
                raise PermissionError
            if error := a.publication_error(task):
                raise reports.WorkflowError(error)
            if not task.published:
                if len(parts) != 4 or parts[3] != "confirm":
                    return "Опубликовать поручение и отправить участникам уведомления?", [
                        [("📨 Подтвердить публикацию", f"assignments:publish:{task.id}:confirm")],
                        back(f"assignments:task:{task.id}")], ""
                client.update_rows(a.TASKS, [{"row_id": task.id, "row": {a.PUBLICATION: a.PUBLISHED}}])
                if not reports.overview(client, user_id).task(task.id).published:
                    raise ditable.LinkedRowUncertain(task.id)
        return "Поручение опубликовано. Уведомления в очереди.", [
            [("📬 Доставка в MAX", f"assignments:delivery:{task.id}")], back(f"assignments:task:{task.id}")], ""
    if op == "delivery":
        task = data.task(row_id)
        if not data.viewer.can_publish(task):
            raise PermissionError
        directory = {row["_id"]: row for row in client.list_rows(a.EMPLOYEES)}
        people = task.participants
        if not people and task.employee_id:
            people = (a.Participant("", task.employee_id, task.employee, task.unit,
                                    "Исполнитель", task.due, a.ACTIVE, "", ""),)
        max_ids = [a.text(row, a.MAX_ID) for row in directory.values()]
        lines = [task.title[:220], "Доставка в MAX"]
        for person in people[:30]:
            uid = a.text(directory.get(person.employee_id, {}), a.MAX_ID)
            label = notices.delivery_label(client.base_uuid, task.id, person.employee_id, uid)
            if uid and max_ids.count(uid) != 1:
                label = "Проверьте дубликат MAX ID"
            lines.append(f"{person.name[:60]} — {label}")
        return "\n".join(lines), [[("🔄 Обновить", f"assignments:delivery:{task.id}")], back(f"assignments:task:{task.id}")], ""
    if op == "dashboard":
        return dashboard(data)
    if op == "report":
        return report_card(data, row_id)
    if op in {"accept", "return"} and len(parts) == 4:
        decision = a.ACCEPTED if op == "accept" else a.REVISION
        draft = reports.review(data, user_id, row_id, parts[3], decision)
        report = data.report(row_id)
        will_close = reports.ready_to_close(data.task(draft.task_id), data.by_task[draft.task_id], report.id)
        effect = ("Приёмка закроет поручение." if will_close else "После приёмки поручение останется в работе.")
        if will_close and any(
                item.kind == a.INTERIM and item.status != a.ACCEPTED for item in data.by_task[draft.task_id]):
            effect += " Остались непринятые промежуточные отчёты. После закрытия редактировать их будет нельзя."
        return _preview(draft, data.task(draft.task_id).title[:240] + ("\n" + effect if op == "accept" else ""))
    if op in {"interim", "final"}:
        draft = reports.begin(data, user_id, row_id, a.INTERIM if op == "interim" else a.FINAL)
        return _preview(draft, data.task(row_id).title[:240] + (f"\n{draft.scope}" if draft.scope else ""))
    if op == "comment":
        task = data.task(row_id)
        if not data.viewer.can_edit(task) or task.state != a.ACTIVE:
            raise PermissionError
        return "Отправьте комментарий одним сообщением.", [back(f"assignments:task:{task.id}")], task.id
    if op in {"task", "ready", "active", "text", "summary"}:
        page = int(parts[3]) if len(parts) == 4 and re.fullmatch(r"[0-9]{1,6}", parts[3]) else 0
        if op == "summary":
            return summary_card(data, row_id, page)
        if op == "text":
            return full_text(data.task(row_id), page)
        return detail(data, row_id, page)
    if op == "page":
        op = "mine"
    page = int(row_id) if re.fullmatch(r"[0-9]{1,6}", row_id) else 0
    return task_list(data, op if op in FILTERS else "mine", page)
