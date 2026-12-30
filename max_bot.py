#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import queue
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import assignment_creation
import assignment_details
import assignment_files
import assignment_menu
import assignment_notices
import assignment_reports
import assignment_roster
import assignments
import execution_dashboard
from assignment_menu import Request as AssignmentRequest, control_buttons as assignment_control_buttons
import case_search
import case_tracking
import ditable
import employee_registry
import excel_builder
import gigachat
import google_sheets
import inspector_registry
import okr_data
import okr_storage
import pdf_pages
import polls
import vacation_schedule
import weekly_reports
from inspector_pdf import write_inspector_pdf
from sud_export import COURTS, write_xlsx


EXCEL_TOOLS_ENABLED = False
API_BASE = os.environ.get("MAX_API_BASE", "https://platform-api2.max.ru")
TOKEN = os.environ.get("MAX_TOKEN", "")
MAX_DAYS = int(os.environ.get("SGSN_MAX_DAYS", os.environ.get("SUD_MAX_DAYS", "45")))
EXPORT_TIMEOUT_SECONDS = int(os.environ.get("SGSN_EXPORT_TIMEOUT_SECONDS", os.environ.get("SUD_EXPORT_TIMEOUT_SECONDS", str(4 * 60 * 60))))
HTTP_TIMEOUT_SECONDS = int(os.environ.get("SGSN_HTTP_TIMEOUT_SECONDS", os.environ.get("SUD_HTTP_TIMEOUT_SECONDS", "20")))
UPLOAD_TIMEOUT_SECONDS = int(os.environ.get("SGSN_UPLOAD_TIMEOUT_SECONDS", os.environ.get("SUD_UPLOAD_TIMEOUT_SECONDS", "120")))
WORKER_COUNT = int(os.environ.get("SGSN_WORKER_COUNT", os.environ.get("SUD_WORKER_COUNT", "2")))
WEEKLY_CHAT_ID_FILE = Path(os.environ.get("SGSN_WEEKLY_CHAT_ID_FILE", "~/.config/sgsn-max-bot/weekly-chat-id")).expanduser()
ACCESS_ADMIN_USER_IDS = {
    item.strip()
    for item in os.environ.get("SGSN_ACCESS_ADMIN_USER_IDS", os.environ.get("SUD_ADMIN_USER_IDS", "23325864")).split(",")
    if item.strip()
}
ALLOWED_USERS_FILE = Path(os.environ.get("SGSN_ALLOWED_USERS_FILE", "~/.config/sgsn-max-bot/allowed-users.json")).expanduser()
ADMINISTRATIVE_USERS_FILE = Path("~/.config/sgsn-max-bot/administrative-user-ids").expanduser()
ADMINISTRATIVE_BUTTON = ("⚖️ Административное производство", "administrative")
ADMINISTRATIVE_ACTIONS = {
    "administrative", "/month", "month", "/week", "week", "/period", "period",
    "period_current", "period_custom", "choose_court", "run_confirm", "/status", "status", "cancel", "/weekly_here", "case_lookup",
    "week_download", "week_refresh", "case_watches",
}
OUTPUT_ROOT = Path("output")
REPORT_FILES = (
    ("report.xlsx", "Excel-отчет"), ("report.pdf", "PDF-версия"), ("report.html", "HTML-отчет"), ("report.csv", "CSV-данные"),
)
POLL_ADMINS_FILE = Path("~/.config/sgsn-max-bot/poll-admin-user-ids").expanduser()
POLLS_BUTTON = ("📊 Опросы", "polls")
POLL_MENU_BUTTONS = [[("📊 К опросам", "polls"), ("🏠 Главное меню", "main")]]
INSPECTOR_CHECKS_BUTTON = ("📋 Мои проверки", "inspector_checks")
WEEK_DOWNLOAD_BUTTON = ("📥 Получить готовую", "week_download")


@dataclass(frozen=True)
class MiniAppLaunch:
    username: str
    payload: str


KeyboardRows = Sequence[Sequence[tuple[str, str | MiniAppLaunch]]]


@dataclass
class Consultation:
    messages: list[dict[str, str]] = field(default_factory=list)
    pending: bool = False


@dataclass
class PdfDocument:
    url: str
    owner: str
    pending: bool = False
    compress: bool = False


@dataclass
class PdfMerge:
    owner: str
    files: list[tuple[str, int]] = field(default_factory=list)
    pending: bool = False
    compare: bool = False


@dataclass
class PollDraft:
    owner: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    question: str = ""
    options: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class CaseLookup:
    number: str


@dataclass
class InspectorRequest:
    user_id: str
    name: str
    period: inspector_registry.Period | None = None
    objects: list[inspector_registry.InspectorObject] | None = None


@dataclass
class ExcelDraft:
    source: str
    file_url: str = ""
    plan: dict | None = None
    pending: bool = False
    clarification: str = ""


@dataclass
class Session:
    step: str = ""
    prev_step: str = ""
    date_from: date | None = None
    date_to: date | None = None
    court: str | None = None
    last_job: str | None = None
    menu_message_id: str | None = None
    consultation: Consultation | None = None
    employee_input: str = ""
    pdf_document: PdfDocument | None = None
    excel: ExcelDraft | None = None
    pdf_merge: PdfMerge | None = None
    poll_draft: PollDraft | None = None
    case_lookup: CaseLookup | None = None
    case_choices: dict[str, tuple[str, case_search.Match]] = field(default_factory=dict)
    inspector_request: InspectorRequest | None = None
    assignment_request: AssignmentRequest | None = None
    assignment_pending: assignment_menu.Pending = ""


@dataclass
class Job:
    id: str
    target: dict
    date_from: date
    date_to: date
    court: str | None
    outdir: Path
    status: str = "queued"
    rows: int = 0
    error: str = ""
    started_at: float = field(default_factory=time.time)
    saved_report: weekly_reports.Report | None = None


sessions: dict[str, Session] = {}
jobs: dict[str, Job] = {}
job_queue: queue.Queue[Job] = queue.Queue()
report_delivery_queue: queue.Queue[Job] = queue.Queue()
consultation_queue: queue.Queue[tuple[dict, Consultation, str]] = queue.Queue(maxsize=8)
excel_queue: queue.Queue[tuple[dict, Session, ExcelDraft, str]] = queue.Queue(maxsize=4)
pdf_queue: queue.Queue[tuple[dict, Session, PdfDocument | PdfMerge, list[int]]] = queue.Queue(maxsize=4)
case_lookup_queue: queue.Queue[tuple[dict, Session, CaseLookup]] = queue.Queue(maxsize=2)
inspector_queue: queue.Queue[tuple[dict, Session, InspectorRequest]] = queue.Queue(maxsize=4)
assignment_queue: queue.Queue[tuple[dict, Session, AssignmentRequest]] = queue.Queue(maxsize=12)
assignment_registry_changed = threading.Event()
assignment_notices_changed = threading.Event()
CONSULTATION_BUTTONS = [[("🏠 Главное меню", "main")]]
EMPLOYEE_ID_BUTTON = ("🪪 Получить ID", "employee_id")
EMPLOYEE_CANCEL_BUTTONS = [[("❌ Отмена", "employee_cancel")]]
EMPLOYEE_ID_HINT = "Чтобы попасть в список сотрудников, нажмите «Получить ID» и введите ФИО."
menu_lock = threading.RLock()
processed_callbacks: dict[str, float] = {}
CALLBACK_TTL_SECONDS = 5 * 60
access_lock = threading.RLock()


def request(method: str, path: str, params: dict | None = None, body: dict | None = None, timeout: int | None = None) -> dict:
    if not TOKEN:
        raise RuntimeError("MAX_TOKEN is not set")
    url = API_BASE + path
    if params:
        url += "?" + urllib.parse.urlencode(params, doseq=True)
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Authorization": TOKEN}
    if body is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout or HTTP_TIMEOUT_SECONDS) as resp:
        raw = resp.read()
    return json.loads(raw.decode() or "{}")


def multipart_upload(url: str, path: Path) -> dict:
    boundary = "----sgsn" + uuid.uuid4().hex
    ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="data"; filename="{path.name}"\r\n'
        f"Content-Type: {ctype}\r\n\r\n"
    ).encode()
    tail = f"\r\n--{boundary}--\r\n".encode()
    data = head + path.read_bytes() + tail
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}", "Content-Length": str(len(data))},
    )
    with urllib.request.urlopen(req, timeout=UPLOAD_TIMEOUT_SECONDS) as resp:
        return json.loads(resp.read().decode() or "{}")


def target_params(target: dict) -> dict:
    if target.get("chat_id"):
        return {"chat_id": target["chat_id"]}
    return {"user_id": target["user_id"]}


def keyboard_button(text: str, value: str | MiniAppLaunch) -> dict:
    if isinstance(value, MiniAppLaunch):
        return {"type": "open_app", "text": text, "web_app": value.username, "payload": value.payload}
    if value.startswith("https://"):
        return {"type": "link", "text": text, "url": value}
    return {"type": "callback", "text": text, "payload": value}


def keyboard(rows: KeyboardRows) -> dict:
    return {
        "type": "inline_keyboard",
        "payload": {"buttons": [[keyboard_button(text, value) for text, value in row] for row in rows]},
    }


def contact_keyboard(show_polls: bool = False, show_administrative: bool = False) -> dict:
    buttons = [
        [{"type": "request_contact", "text": "📱 Поделиться контактом"}],
        [{"type": "callback", "text": EMPLOYEE_ID_BUTTON[0], "payload": EMPLOYEE_ID_BUTTON[1]}],
    ]
    if show_polls:
        buttons.append([{"type": "callback", "text": POLLS_BUTTON[0], "payload": POLLS_BUTTON[1]}])
    if show_administrative:
        buttons.append([{"type": "callback", "text": ADMINISTRATIVE_BUTTON[0], "payload": ADMINISTRATIVE_BUTTON[1]}])
    return {
        "type": "inline_keyboard",
        "payload": {"buttons": buttons},
    }


def message_id(response: dict) -> str | None:
    return (
        response.get("message_id")
        or response.get("mid")
        or (response.get("body") or {}).get("mid")
        or ((response.get("message") or {}).get("body") or {}).get("mid")
        or (response.get("message") or {}).get("message_id")
    )


def send_text(target: dict, text: str, buttons: KeyboardRows | None = None) -> dict:
    body = {"text": text[:4000]}
    if buttons:
        body["attachments"] = [keyboard(buttons)]
    response = request("POST", "/messages", target_params(target), body)
    time.sleep(0.55)
    return response


def send_contact_request(target: dict) -> None:
    show_polls = normalize_user_id(target.get("user_id")) in poll_admin_ids()
    show_administrative = can_access_administrative(target)
    text = "Доступ закрыт. Нажмите кнопку и поделитесь контактом, заявка уйдет администратору."
    if show_administrative:
        text = "Административное производство доступно. Для доступа к другим разделам поделитесь контактом."
    body = {
        "text": text,
        "attachments": [contact_keyboard(show_polls, show_administrative)],
    }
    response = request("POST", "/messages", target_params(target), body)
    if show_polls or show_administrative:
        remember_menu(target, get_session(target), message_id(response))
    time.sleep(0.55)


def menu_edit_is_permanent(exc: Exception) -> bool:
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code in {400, 403, 404}
    text = str(exc).lower()
    return any(part in text for part in ("wrong.author", "not found", "not_found", "404"))


def show_menu(target: dict, text: str, buttons: KeyboardRows) -> bool:
    with menu_lock:
        sess = get_session(target)
        body = {"text": text[:4000], "attachments": [keyboard(buttons)]}
        previous = sess.menu_message_id
        if previous:
            try:
                response = request("PUT", "/messages", {"message_id": previous}, body)
                if response.get("success") is False:
                    raise RuntimeError(response.get("message") or "menu edit failed")
                time.sleep(0.55)
                return True
            except Exception as exc:
                if not menu_edit_is_permanent(exc):
                    print(f"menu edit error: {exc}", file=sys.stderr)
                    return False
        response = send_text(target, text, buttons)
        mid = message_id(response)
        if response.get("success") is False or not isinstance(mid, str) or not mid:
            return False
        remember_menu(target, sess, mid)
        if previous and previous != mid and private_menu_user(target):
            remove_or_resolve_message(previous, "Меню обновлено.")
        return True


def safe_show_menu(target: dict, text: str, buttons: KeyboardRows) -> bool:
    try:
        return show_menu(target, text, buttons)
    except Exception as exc:
        print(f"menu send error: {exc}", file=sys.stderr)
        return False


def ask_consultant(target: dict, consultation: Consultation, text: str) -> None:
    if not text or len(text) > 2000:
        show_menu(target, "Напишите вопрос длиной до 2000 символов.", CONSULTATION_BUTTONS)
    elif consultation.pending:
        show_menu(target, "Подождите ответа на предыдущий вопрос.", CONSULTATION_BUTTONS)
    else:
        consultation.pending = True
        try:
            consultation_queue.put_nowait((target, consultation, text))
        except queue.Full:
            consultation.pending = False
            show_menu(target, "Консультант занят. Попробуйте чуть позже.", CONSULTATION_BUTTONS)


def consultation_worker() -> None:
    client = gigachat.GigaChat()
    while True:
        target, consultation, text = consultation_queue.get()
        try:
            sess = sessions[session_key(target)]
            if sess.step != "consultant" or sess.consultation is not consultation:
                continue
            messages = [*consultation.messages, {"role": "user", "content": text}]
            try:
                answer = client.answer(messages)[:4000]
            except Exception as exc:
                # Provider errors can contain request data. Log only the failure category.
                status = f" HTTP {exc.code}" if isinstance(exc, urllib.error.HTTPError) else ""
                print(f"GigaChat error: {type(exc).__name__}{status}", file=sys.stderr)
                answer = "Не удалось получить ответ от GigaChat. Попробуйте позже."
            else:
                consultation.messages = [*messages, {"role": "assistant", "content": answer}][-6:]
            if sess.step == "consultant" and sess.consultation is consultation:
                safe_show_menu(target, answer, CONSULTATION_BUTTONS)
        finally:
            consultation.pending = False
            consultation_queue.task_done()


def answer_callback(callback_id: str, text: str = "") -> None:
    if callback_id:
        request("POST", "/answers", {"callback_id": callback_id}, {"notification": text or "Принято"})


def ack_callback(callback_id: str) -> None:
    def run() -> None:
        try:
            answer_callback(callback_id, "Принято")
        except Exception as exc:
            print(f"callback answer error: {exc}", file=sys.stderr)

    if callback_id:
        threading.Thread(target=run, daemon=True).start()


def safe_ack_callback(callback_id: str) -> None:
    try:
        ack_callback(callback_id)
    except Exception as exc:
        print(f"callback answer error: {exc}", file=sys.stderr)


def normalize_user_id(user_id: object) -> str:
    return str(user_id).strip().removeprefix("user:")


def load_allowed_users() -> set[str]:
    with access_lock:
        try:
            payload = json.loads(ALLOWED_USERS_FILE.read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, json.JSONDecodeError):
            return set()
    users = payload.get("users") if isinstance(payload, dict) else payload
    if not isinstance(users, list):
        return set()
    return {normalize_user_id(item) for item in users if normalize_user_id(item)}


def save_allowed_users(users: set[str]) -> None:
    with access_lock:
        ALLOWED_USERS_FILE.parent.mkdir(parents=True, exist_ok=True)
        ALLOWED_USERS_FILE.write_text(json.dumps({"users": sorted(users)}, ensure_ascii=False, indent=2), encoding="utf-8")


def is_admin(user_id: object) -> bool:
    return normalize_user_id(user_id) in {normalize_user_id(item) for item in ACCESS_ADMIN_USER_IDS}


def is_allowed(target: dict) -> bool:
    user_id = target.get("user_id")
    return bool(user_id) and (is_admin(user_id) or normalize_user_id(user_id) in load_allowed_users())


def read_user_ids(path: Path) -> set[str]:
    try:
        ids = path.read_text(encoding="utf-8").split()
    except (OSError, UnicodeError):
        return set()
    return {user_id for user_id in ids if re.fullmatch(r"[1-9][0-9]{0,18}", user_id)}


def can_access_administrative(target: dict, *, allow_group: bool = False) -> bool:
    if not allow_group and target.get("chat_id") and not target.get("_private_chat"):
        return False
    return normalize_user_id(target.get("user_id")) in read_user_ids(ADMINISTRATIVE_USERS_FILE)


def send_due_vacation_reminders(now: datetime) -> None:
    if now.hour < 9:
        return
    approved = load_allowed_users() | {normalize_user_id(user_id) for user_id in ACCESS_ADMIN_USER_IDS}
    for user_id, start, end in vacation_schedule.due_reminders(approved, now.date()):
        stamp = int(time.time())
        retry_at = stamp + max(300, HTTP_TIMEOUT_SECONDS + 60)
        if not vacation_schedule.claim_reminder(user_id, start, stamp, retry_at):
            continue
        try:
            response = send_text(
                {"user_id": user_id},
                f"Напоминание о предстоящем отпуске.\nДаты: {vacation_schedule.format_period(start, end)}.",
            )
            if response.get("success") is False:
                raise RuntimeError("MAX rejected the vacation reminder")
        except Exception as error:
            status = f" HTTP {error.code}" if isinstance(error, urllib.error.HTTPError) else ""
            print(f"Vacation reminder failed: {type(error).__name__}{status}", file=sys.stderr)
        else:
            vacation_schedule.mark_reminder_sent(user_id, start, retry_at)


def vacation_reminder_worker() -> None:
    timezone = ZoneInfo("Asia/Yekaterinburg")
    while True:
        try:
            send_due_vacation_reminders(datetime.now(timezone))
        except Exception as error:
            print(f"Vacation reminder check failed: {type(error).__name__}", file=sys.stderr)
        time.sleep(60)


def contact_from_target(target: dict) -> dict:
    contact = target.get("_contact")
    return contact if isinstance(contact, dict) else {}


def contact_label(contact: dict) -> str:
    parts = [
        str(contact.get("name") or contact.get("first_name") or "").strip(),
        str(contact.get("last_name") or "").strip(),
    ]
    name = " ".join(part for part in parts if part)
    phone = str(contact.get("phone") or contact.get("phone_number") or contact.get("phone_num") or "").strip()
    if name and phone:
        return f"{name}, {phone}"
    return name or phone or "контакт без имени/телефона"


def access_buttons(user_id: object) -> list[list[tuple[str, str]]]:
    normalized = normalize_user_id(user_id)
    return [[("✅ Разрешить", f"access:allow:{normalized}"), ("❌ Запретить", f"access:deny:{normalized}")]]


def remove_or_resolve_message(source_message_id: str, text: str) -> None:
    params = {"message_id": source_message_id}
    try:
        if request("DELETE", "/messages", params).get("success") is True:
            return
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return
        print(f"message delete error: {error}", file=sys.stderr)
    except Exception as error:
        print(f"message delete error: {error}", file=sys.stderr)
    try:
        result = request("PUT", "/messages", params, {"text": text[:4000], "attachments": []})
        if result.get("success") is False:
            print("message edit was rejected", file=sys.stderr)
    except Exception as error:
        print(f"message edit error: {error}", file=sys.stderr)


def handle_access_decision(target: dict, action: str, callback_id: str, source_message_id: str = "") -> bool:
    if not action.startswith(("access:allow:", "access:deny:")):
        return False
    if not is_admin(target.get("user_id")):
        if callback_id:
            answer_callback(callback_id, "Недостаточно прав")
        return True
    allowed = action.startswith("access:allow:")
    user_id = normalize_user_id(action.rsplit(":", 1)[1])
    if allowed:
        users = load_allowed_users()
        users.add(user_id)
        save_allowed_users(users)
        assignment_registry_changed.set()
    text = f"Пользователь {user_id} {'разрешен' if allowed else 'отклонен'}."
    try:
        if allowed:
            recipient = {"user_id": user_id}
            show_menu(recipient, f"Доступ разрешен.\n\n{EMPLOYEE_ID_HINT}", main_buttons(recipient))
        else:
            send_text({"user_id": user_id}, "Доступ отклонен администратором.")
    except Exception as error:
        print(f"access decision user notification error: {error}", file=sys.stderr)
    if callback_id:
        try:
            answer_callback(callback_id, text)
        except Exception as error:
            print(f"access decision callback error: {error}", file=sys.stderr)
    if source_message_id:
        remove_or_resolve_message(source_message_id, text)
    else:
        send_text(target, text)
    return True


def request_access(target: dict) -> None:
    user_id = normalize_user_id(target.get("user_id"))
    contact = contact_from_target(target)
    if not contact:
        send_contact_request(target)
        return
    text = f"Заявка на доступ к SGSN MAX bot.\nПользователь: {user_id}\nКонтакт: {contact_label(contact)}"
    for admin_id in sorted(ACCESS_ADMIN_USER_IDS):
        try:
            send_text({"user_id": normalize_user_id(admin_id)}, text, access_buttons(user_id))
        except Exception as exc:
            print(f"access request admin notify error: {exc}", file=sys.stderr)
    send_text(
        target,
        f"Контакт получен. Заявка отправлена администратору.\n\n{EMPLOYEE_ID_HINT}",
        [[EMPLOYEE_ID_BUTTON]],
    )


def upload_and_send_file(target: dict, path: Path, caption: str) -> None:
    upload_and_send_files(target, [path], caption)


def upload_and_send_files(
    target: dict, paths: list[Path], caption: str, *, can_deliver: Callable[[], bool] | None = None,
) -> None:
    attachments = []
    for path in paths:
        if can_deliver is not None and not can_deliver():
            return
        upload = request("POST", "/uploads", {"type": "file"})
        payload = multipart_upload(upload["url"], path)
        attachments.append({"type": "file", "payload": payload})
    body = {"text": caption, "attachments": attachments}
    delays = (1, 2, 4, 8, 16)
    for delay in delays:
        time.sleep(delay)
        if can_deliver is not None and not can_deliver():
            return
        try:
            request("POST", "/messages", target_params(target), body)
            time.sleep(0.55)
            return
        except Exception:
            if delay == delays[-1]:
                raise


def pdf_attachment(file: dict) -> tuple[str, int]:
    filename = file.get("filename")
    if not isinstance(filename, str) or not filename.lower().endswith(".pdf"):
        raise pdf_pages.PdfError("Прикрепите файл с расширением .pdf.")
    size = file.get("size")
    size = max(0, size) if isinstance(size, int) else 0
    if size > pdf_pages.MAX_BYTES:
        raise pdf_pages.PdfError("PDF больше 64 МБ. Пришлите файл меньшего размера.")
    payload = file.get("payload")
    url = payload.get("url") if isinstance(payload, dict) else None
    if not isinstance(url, str) or not url:
        raise pdf_pages.PdfError("Не удалось открыть вложение. Пришлите PDF ещё раз.")
    pdf_pages.media_host(url)
    return url, size


def queue_pdf_job(target: dict, sess: Session, document: PdfDocument | PdfMerge, pages: list[int]) -> None:
    document.pending = True
    try:
        pdf_queue.put_nowait((target, sess, document, pages))
    except queue.Full:
        document.pending = False
        send_text(target, "Бот уже обрабатывает несколько файлов. Попробуйте чуть позже.")


def handle_pdf_input(target: dict, sess: Session, text: str) -> None:
    if target.get("chat_id") and not target.get("_private_chat"):
        return
    owner = normalize_user_id(target["user_id"])
    document = sess.pdf_document
    if document and document.owner == owner and document.pending:
        send_text(target, "Подождите, бот готовит PDF.")
        return
    files = target.get("_files", [])
    if files:
        if len(files) != 1:
            send_text(target, "Пришлите один файл с расширением .pdf.")
            return
        try:
            url, _ = pdf_attachment(files[0])
        except ValueError as exc:
            send_text(target, str(exc))
            return
        sess.pdf_document = PdfDocument(url, owner, compress=sess.step == "pdf_compress")
        if sess.pdf_document.compress:
            queue_pdf_job(target, sess, sess.pdf_document, [])
        else:
            send_text(target, "Напишите номера страниц, например 3–5, 12. Считайте с первой страницы PDF.")
        return
    if not document or document.owner != owner or sess.step == "pdf_compress":
        send_text(target, "Сначала прикрепите PDF-файл.")
        return
    try:
        pages = pdf_pages.parse_selection(text)
    except pdf_pages.PdfError as exc:
        send_text(target, str(exc))
        return
    queue_pdf_job(target, sess, document, pages)


def pdf_tool_buttons() -> list[list[tuple[str, str]]]:
    return [
        [("✂️ Вынуть листы из PDF", "pdf_extract")],
        [("📎 Склеить PDF", "pdf_merge")],
        [("🗜️ Сжать PDF", "pdf_compress")],
        [("🔍 Сравнить два PDF", "pdf_compare")],
        [("🏠 Главное меню", "main")],
    ]


def handle_pdf_merge(target: dict, sess: Session, action: str) -> None:
    task = sess.pdf_merge
    if not task or task.owner != normalize_user_id(target.get("user_id")) or (target.get("chat_id") and not target.get("_private_chat")):
        return
    if task.pending:
        send_text(target, "Подождите, бот готовит PDF.")
        return
    restart = "pdf_compare" if task.compare else "pdf_merge"
    run = restart + "_run"
    if action == run and len(task.files) >= 2:
        queue_pdf_job(target, sess, task, [])
        return
    try:
        added = [pdf_attachment(file) for file in target.get("_files", [])]
        files = [*task.files, *added]
        if task.compare and (len(files) > 2 or sum(size for _, size in files) > pdf_pages.MAX_BYTES):
            raise pdf_pages.PdfError("Для сравнения нужны два PDF общим размером до 64 МБ.")
        if len(files) > pdf_pages.MAX_MERGE_FILES or sum(size for _, size in files) > pdf_pages.MAX_BYTES:
            raise pdf_pages.PdfError(f"Можно склеить до {pdf_pages.MAX_MERGE_FILES} файлов общим размером до 64 МБ.")
    except ValueError as exc:
        send_text(target, str(exc))
        return
    task.files = files
    text = f"Добавлено файлов — {len(files)}. "
    buttons = [[("🔄 Начать заново", restart)], nav_buttons("pdf_tools")]
    if task.compare:
        if len(files) == 2:
            text = "Обе версии получены. Нажмите «Сравнить»."
            buttons.insert(0, [("🔍 Сравнить", run)])
        elif files:
            text = "Первая версия получена. Пришлите новый PDF."
        else:
            text = "Пришлите старый PDF, затем новый."
    elif len(files) >= 2:
        text += "Пришлите ещё PDF или нажмите «Склеить»."
        buttons.insert(0, [("📎 Склеить", run)])
    else:
        text += "Пришлите ещё PDF. Нужно минимум два файла."
    show_menu(target, text, buttons)


def pdf_size(bytes_count: int) -> str:
    if bytes_count >= 1024 * 1024:
        return f"{bytes_count / (1024 * 1024):.2f} МБ".replace(".", ",")
    return f"{bytes_count / 1024:.1f} КБ".replace(".", ",")


def pdf_worker() -> None:
    while True:
        target, sess, document, pages = pdf_queue.get()
        error = ""
        try:
            if (document is not sess.pdf_document and document is not sess.pdf_merge) or not is_allowed(target):
                continue
            with tempfile.TemporaryDirectory(prefix="sgsn-pdf-") as temp:
                if isinstance(document, PdfMerge):
                    sources = []
                    remaining = pdf_pages.MAX_BYTES
                    deadline = time.monotonic() + pdf_pages.MERGE_DOWNLOAD_TIMEOUT_SECONDS
                    for url, _ in document.files:
                        source = Path(temp) / f"input-{len(sources) + 1}.pdf"
                        pdf_pages.download(url, source, TOKEN, max_bytes=remaining, deadline=deadline)
                        remaining -= source.stat().st_size
                        sources.append(source)
                    if document.compare:
                        result = Path(temp) / "pdf-comparison.txt"
                        caption = pdf_pages.compare_files(*sources, result)
                    else:
                        result = Path(temp) / "merged.pdf"
                        pdf_pages.merge_files(sources, result)
                        caption = f"Готово. Склеено файлов — {len(sources)}."
                    if sess.pdf_merge is document and is_allowed(target):
                        upload_and_send_file(target, result, caption)
                        with menu_lock:
                            if sess.pdf_merge is document:
                                sess.pdf_merge = None
                                sess.step = ""
                                safe_show_menu(target, "Работа с PDF", pdf_tool_buttons())
                else:
                    source = Path(temp) / "source.pdf"
                    pdf_pages.download(document.url, source, TOKEN)
                    if document.compress:
                        result = Path(temp) / "compressed.pdf"
                        smaller = pdf_pages.compress_file(source, result)
                        if sess.pdf_document is document and is_allowed(target):
                            original = pdf_size(source.stat().st_size)
                            if smaller:
                                reduced = pdf_size(result.stat().st_size)
                                upload_and_send_file(target, result, f"Сжатая копия. Было {original}, стало {reduced}.")
                            else:
                                send_text(target, f"Сжатие не уменьшило размер. Исходный PDF — {original}.")
                    else:
                        result = Path(temp) / "selected-pages.pdf"
                        pdf_pages.extract_pages(source, result, pages)
                        if sess.pdf_document is document and is_allowed(target):
                            upload_and_send_file(target, result, f"Готово. Страниц в файле — {len(pages)}.")
        except pdf_pages.PdfError as exc:
            error = str(exc)
        except Exception as exc:
            print(f"PDF processing error: {type(exc).__name__}", file=sys.stderr)
            error = "Не удалось подготовить PDF. Пришлите файл ещё раз или повторите попытку позже."
        finally:
            document.pending = False
            pdf_queue.task_done()
        if error and (sess.pdf_document is document or sess.pdf_merge is document) and is_allowed(target):
            try:
                send_text(target, error)
            except Exception as exc:
                print(f"PDF reply error: {type(exc).__name__}", file=sys.stderr)


def excel_buttons() -> list[list[tuple[str, str]]]:
    return [
        [(label, f"excel:{source}")] for source, label in excel_builder.SOURCES.items()
    ] + [[("🏠 Главное меню", "main")]]


def handle_excel(target: dict, sess: Session, action: str, message: str) -> None:
    if target.get("chat_id") and not target.get("_private_chat"):
        send_text(target, "Откройте личный чат с ботом для работы с Excel.")
        return
    if excel_builder.openpyxl is None:
        show_menu(target, "Подготовка Excel временно недоступна.", [[("🏠 Главное меню", "main")]])
        return
    if action == "excel_tools":
        sess.excel = None
        sess.step = ""
        show_menu(target, "Работа с Excel. Выберите источник таблицы.", excel_buttons())
        return
    if action.startswith("excel:"):
        source = action.partition(":")[2]
        if source not in excel_builder.SOURCES:
            return
        sess.excel = ExcelDraft(source)
        sess.step = "excel"
        prompts = {
            "blank": 'Опишите таблицу. Например «Журнал выездов с выпадающим списком статусов» или «Столбцы: дата, объект, инспектор».',
            "file": 'Пришлите XLSX до 10 МБ с шапкой в первой заполненной строке. Затем опишите результат. Например «Нужны ФИО, объект, срок. Отсортируй по фамилии».',
            "objects": 'Опишите отчёт по своим объектам. Например «Нужны объект, организация, статус. Сводка по статусам».',
            "checks": 'Укажите период и состав отчёта. Например «Март 2027. Нужны объект, мероприятие, плановый срок проверки. Отсортируй по сроку».',
        }
        show_menu(target, prompts[source], [nav_buttons("excel_tools")])
        return
    draft = sess.excel
    if draft is None:
        return
    if draft.pending:
        send_text(target, "Предыдущая таблица ещё готовится.")
        return
    if files := target.get("_files", []):
        try:
            if draft.source != "file" or len(files) != 1 or not assignment_files.validate(files[0]).lower().endswith(".xlsx"):
                raise ValueError
        except ValueError:
            send_text(target, "Для вложений выберите «Из файла Excel» и пришлите один XLSX до 10 МБ.")
            return
        draft.file_url = files[0]["payload"]["url"]
        draft.plan = None
        draft.clarification = ""
        if not message:
            send_text(target, "Файл получен. Опишите, какие столбцы, порядок и сводку сделать.")
            return
    if draft.source == "file" and not draft.file_url:
        send_text(target, "Сначала прикрепите файл XLSX.")
        return
    if not 0 < len(message) <= excel_builder.MAX_REQUEST:
        send_text(target, "Опишите таблицу одним сообщением до 2 500 символов.")
        return
    draft.pending = True
    try:
        excel_queue.put_nowait((target, sess, draft, message))
    except queue.Full:
        draft.pending = False
        send_text(target, "Бот уже готовит несколько таблиц. Попробуйте чуть позже.")


def excel_worker() -> None:
    while True:
        target, sess, draft, message = excel_queue.get()
        user_id = normalize_user_id(target.get("user_id"))
        name = None

        def can_deliver() -> bool:
            return (sess.excel is draft and sess.step == "excel" and is_allowed(target)
                    and (name is None or inspector_registry.confirmed_name(user_id) == name))

        try:
            if not can_deliver():
                continue
            today = datetime.now(ZoneInfo("Asia/Yekaterinburg")).date()
            catalog = {}
            sheets = {}
            note = ""
            if draft.source == "file":
                try:
                    data = assignment_files.download_max_file(draft.file_url, TOKEN)
                except (OSError, ValueError):
                    raise excel_builder.ExcelError("Не удалось загрузить XLSX. Прикрепите файл ещё раз.") from None
                sheets = excel_builder.read_book(data)
                catalog = {sheet: rows[0] for sheet, rows in sheets.items()}
            elif draft.source in {"objects", "checks"}:
                name = inspector_registry.confirmed_name(user_id)
                if not name:
                    raise excel_builder.ExcelError("Сначала подтвердите ФИО через «Получить ID» в главном меню.")
                if draft.source == "objects":
                    headers = inspector_registry.OBJECT_HEADERS
                else:
                    headers = [*inspector_registry.CHECK_HEADERS, "Инспектор"]
                catalog = {excel_builder.SOURCES[draft.source]: headers}
            instruction = message
            if draft.clarification:
                instruction = f"{message}. {draft.clarification}"
            plan = excel_builder.make_plan(draft.source, instruction, catalog, draft.plan, today)
            rows = sheets.get(plan.get("sheet"))
            if name:
                client = inspector_registry.connect()
                objects = inspector_registry.load_objects(client, name)
                if draft.source == "objects":
                    rows = inspector_registry.object_rows(objects)
                else:
                    start = date.fromisoformat(plan["start"])
                    end = date.fromisoformat(plan["end"])
                    period = inspector_registry.Period(start, end, "")
                    found, unknown = inspector_registry.checks_in_period(inspector_registry.check_rows(client, objects), period)
                    rows = [headers, *[[*row, name] for row in found[1:]]]
                    note = f"Период {start:%d.%m.%Y}–{end:%d.%m.%Y}. Строк без определённого периода — {unknown}."
            if not can_deliver():
                continue
            with tempfile.TemporaryDirectory(prefix="sgsn-excel-") as temp:
                result = Path(temp) / "report.xlsx"
                count = excel_builder.write_report(result, plan, rows, today, note)
                caption = f"📊 {plan['title']}\n"
                caption += f"Строк в отчёте — {count}." if rows is not None else "Шаблон готов к заполнению."
                if note:
                    caption += f"\n{note}"
                caption += '\nДля правки напишите, например «Добавь столбец "Примечание"».'
                upload_and_send_files(target, [result], caption, can_deliver=can_deliver)
                if can_deliver():
                    draft.plan = plan
                    draft.clarification = ""
        except Exception as exc:
            if isinstance(exc, (excel_builder.ExcelError, inspector_registry.RegistryError)):
                reply = str(exc)
                if draft.plan is None and not draft.clarification:
                    draft.clarification = message
            else:
                print(f"Excel report error: {type(exc).__name__}", file=sys.stderr)
                reply = "Не удалось подготовить Excel. Попробуйте ещё раз."
            try:
                if can_deliver():
                    send_text(target, reply)
            except Exception as delivery_error:
                print(f"Excel reply error: {type(delivery_error).__name__}", file=sys.stderr)
        finally:
            draft.pending = False
            excel_queue.task_done()


def poll_vote_buttons(poll_id: str, options: list[str]) -> list[list[tuple[str, str]]]:
    return [[(option, f"poll_vote:{poll_id}:{index}")] for index, option in enumerate(options)]


def poll_admin_ids() -> set[str]:
    return read_user_ids(POLL_ADMINS_FILE)


def poll_recipients() -> tuple[dict[str, str], str]:
    name_key = employee_registry.name_key
    admins = {user_id: f"MAX ID {user_id}" for user_id in poll_admin_ids()}
    members = {}
    assigned = set()
    for name, user_id, status in employee_registry.comparison_rows()[1:]:
        key = name_key(name)
        if status == "Совпало по ФИО" and re.fullmatch(r"[1-9][0-9]{0,18}", user_id) and key not in assigned:
            members[user_id] = name
            assigned.add(key)
    if not ditable.enabled():
        return admins | members, "registry"

    try:
        client = ditable.Ditable()
        table = client.find_table()
        if not table:
            raise RuntimeError("Employee table not found")
        columns = {column["name"]: column["key"] for column in table["columns"]}
        ids = columns["MAX ID"]
        names = columns["ФИО"]
        roster_names = employee_registry.roster_names()
        roster = {name_key(name): name for name in roster_names}
        counts = Counter(map(name_key, roster_names))
        candidates = set()
        for row in client.list_rows():
            name = row.get("ФИО", row.get(names))
            user_id = normalize_user_id(row.get("MAX ID", row.get(ids)))
            if not isinstance(name, str) or not re.fullmatch(r"[1-9][0-9]{0,18}", user_id):
                continue
            key = name_key(" ".join(name.split()))
            if counts[key] == 1 and key not in assigned and user_id not in members:
                candidates.add((user_id, key))
        id_counts = Counter(user_id for user_id, _ in candidates)
        name_counts = Counter(key for _, key in candidates)
        for user_id, key in candidates:
            if id_counts[user_id] == name_counts[key] == 1:
                members[user_id] = roster[key]
    except Exception as exc:
        print(f"Poll Ditable read error: {type(exc).__name__}", file=sys.stderr)
        return admins | members, "registry_only"
    return admins | members, "combined"


def poll_worker() -> None:
    recovered = False
    completed = None
    while True:
        try:
            if not recovered:
                polls.recover_notifications()
                recovered = True
            if completed:
                polls.finish_notification(*completed)
                completed = None
            poll_id = polls.pending_audience()
            if poll_id:
                members, source = poll_recipients()
                polls.set_audience(poll_id, members, source)
            job = polls.claim_notification()
            if job:
                state = "sent"
                try:
                    response = send_text(
                        {"user_id": int(job["user_id"])}, f"Новый опрос\n\n{job['question']}",
                        poll_vote_buttons(job["id"], json.loads(job["options"])),
                    )
                    if response.get("success") is False:
                        state = "failed"
                except urllib.error.HTTPError as exc:
                    state = "failed" if 400 <= exc.code < 500 else "unknown"
                except Exception as exc:
                    print(f"Poll delivery error: {type(exc).__name__}", file=sys.stderr)
                    state = "unknown"
                completed = (job["id"], job["user_id"], state)
                continue
        except Exception as exc:
            print(f"Poll worker error: {type(exc).__name__}", file=sys.stderr)
        time.sleep(5)


def show_poll_list(target: dict, user_id: str, admin: bool, page: int = 0) -> None:
    listed = polls.list_polls(user_id, admin, page)
    buttons = [[("➕ Создать опрос", "poll_new")]] if admin else []
    for poll in listed[:polls.PAGE_SIZE]:
        label = "Закрыт · " if poll["closed"] else ""
        buttons.append([(label + poll["question"][:50], f"poll_view:{poll['id']}")])
    navigation = []
    if page:
        navigation.append(("⬅️ Назад", f"poll_list:{page - 1}"))
    if len(listed) > polls.PAGE_SIZE:
        navigation.append(("➡️ Дальше", f"poll_list:{page + 1}"))
    if navigation:
        buttons.append(navigation)
    buttons.append([("🏠 Главное меню", "main")])
    show_menu(target, "Опросы" if listed else "Опросов пока нет.", buttons)


def show_poll(target: dict, poll_id: str, user_id: str, admin: bool, failures_page: int | None = None) -> None:
    details = polls.details(poll_id, user_id, admin)
    if not details:
        show_menu(target, "Этот опрос вам недоступен.", POLL_MENU_BUTTONS)
        return
    poll, members = details
    options = json.loads(poll["options"])
    question = poll["question"]
    if not admin:
        choice = members[0]["choice"]
        if poll["closed"]:
            show_menu(target, f"{question}\n\nОпрос закрыт.", POLL_MENU_BUTTONS)
        elif choice is not None:
            show_menu(target, f"{question}\n\nВаш ответ — {options[choice]}.", POLL_MENU_BUTTONS)
        else:
            show_menu(target, question, poll_vote_buttons(poll_id, options) + POLL_MENU_BUTTONS)
        return

    failures = [member["full_name"] for member in members if member["delivery"] in {"failed", "unknown"}]
    if failures_page is not None:
        start = failures_page * 12
        buttons = []
        if failures_page:
            buttons.append([("⬅️ Предыдущие", f"poll_failures:{poll_id}:{failures_page - 1}")])
        if start + 12 < len(failures):
            buttons.append([("➡️ Следующие", f"poll_failures:{poll_id}:{failures_page + 1}")])
        buttons.append([("📊 К результатам", f"poll_view:{poll_id}")])
        names = "\n".join(failures[start:start + 12]) or "Нет сотрудников на этой странице."
        show_menu(target, f"Отправка не подтверждена у {len(failures)} сотрудников\n\n{names}", buttons)
        return

    votes = Counter(member["choice"] for member in members if member["choice"] is not None)
    delivery = Counter(member["delivery"] for member in members)
    lines = [question, "Опрос закрыт" if poll["closed"] else "Опрос открыт", ""]
    lines.extend(f"{option} — {votes[index]}" for index, option in enumerate(options))
    lines.append(f"Всего голосов — {votes.total()}")
    if poll["audience_source"] is not None:
        lines.extend([
            "", f"Отправлено в MAX — {delivery['sent']} из {len(members)}",
            f"Ожидают отправки — {delivery['pending'] + delivery['sending']}",
            f"Отправка не подтверждена — {len(failures)}",
        ])
        if delivery["cancelled"]:
            lines.append(f"Отменено при закрытии — {delivery['cancelled']}")
        if poll["audience_source"] == "registry_only":
            lines.append("DiTable был недоступен. Использован список бота.")
    elif not poll["closed"]:
        lines.extend(["", "Бот формирует список получателей."])
    buttons = [[("🔄 Обновить результаты", f"poll_view:{poll_id}")]]
    if failures:
        buttons.append([("⚠️ Кому не отправилось", f"poll_failures:{poll_id}:0")])
    if not poll["closed"]:
        buttons.append([("🔒 Закрыть опрос", f"poll_close:{poll_id}")])
    show_menu(target, "\n".join(lines), buttons + POLL_MENU_BUTTONS)


def handle_poll_menu(target: dict, sess: Session, action: str, text: str) -> None:
    if not target.get("user_id") or (target.get("chat_id") and not target.get("_private_chat")):
        send_text(target, "Откройте опросы в личном чате с ботом.")
        return
    user_id = normalize_user_id(target["user_id"])
    admin = user_id in poll_admin_ids()
    verb, _, value = action.partition(":")
    draft = sess.poll_draft
    if action and verb != "poll_publish":
        sess.poll_draft = None
    if verb in {"polls", "/polls", "poll_list"}:
        show_poll_list(target, user_id, admin, int(value) if re.fullmatch(r"[0-9]{1,6}", value) else 0)
    elif verb == "poll_view":
        show_poll(target, value, user_id, admin)
    elif not admin:
        show_menu(target, "Управление опросами доступно администраторам опросов.", POLL_MENU_BUTTONS)
    elif verb == "poll_close":
        polls.close(value)
        show_poll(target, value, user_id, admin)
    elif verb == "poll_failures":
        poll_id, _, page = value.partition(":")
        if re.fullmatch(r"[0-9]{1,6}", page):
            show_poll(target, poll_id, user_id, admin, int(page))
    elif verb == "poll_new":
        sess.poll_draft = PollDraft(user_id)
        show_menu(target, "Напишите вопрос для сотрудников.", POLL_MENU_BUTTONS)
    elif not draft or draft.owner != user_id:
        show_menu(target, "Откройте «Опросы» и создайте новый опрос.", POLL_MENU_BUTTONS)
    elif verb == "poll_publish":
        if value == draft.id and draft.options:
            polls.publish(draft.id, draft.question, draft.options)
            sess.poll_draft = None
            show_poll(target, draft.id, user_id, admin)
    elif not draft.question:
        if not text or len(text) > 400:
            show_menu(target, "Введите вопрос длиной до 400 символов.", POLL_MENU_BUTTONS)
            return
        draft.question = text
        show_menu(target, "Пришлите от двух до восьми вариантов ответа одним сообщением. Каждый вариант с новой строки.", POLL_MENU_BUTTONS)
    elif not draft.options:
        options = [line.strip() for line in text.splitlines() if line.strip()]
        if not 2 <= len(options) <= 8 or max(map(len, options)) > 60 or len({o.casefold() for o in options}) != len(options):
            show_menu(target, "Пришлите от двух до восьми разных вариантов, каждый с новой строки и до 60 символов.", POLL_MENU_BUTTONS)
            return
        draft.options = options
        preview = "\n".join(["Предпросмотр", "", draft.question, "", *options, "", "После публикации бот разошлёт опрос сотрудникам."])
        show_menu(target, preview, [[("📣 Опубликовать и оповестить", f"poll_publish:{draft.id}")]] + POLL_MENU_BUTTONS)


def can_view_okr(target: dict) -> bool:
    if target.get("chat_id") and not target.get("_private_chat"):
        return False
    return normalize_user_id(target.get("user_id")) in okr_viewer_ids()


# This cache is refreshed by the existing private OKR access publisher.
# Chat handlers never perform a DITable request or block on that network.
_okr_employee_registry_snapshot: tuple[float, frozenset[str]] = (0.0, frozenset())
_OKR_EMPLOYEE_REGISTRY_TTL = 125


def _okr_ditable_employee_ids() -> frozenset[str]:
    if not ditable.enabled():
        return frozenset()
    client = ditable.Ditable()
    table = client.find_table()
    if not table:
        return frozenset()
    id_columns = [c for c in table["columns"] if c["name"] == "MAX ID" and c["type"] == "text"]
    if len(id_columns) != 1:
        return frozenset()
    key = id_columns[0]["key"]
    ids: Counter[str] = Counter()
    for row in client.list_rows():
        value = row.get("MAX ID", row.get(key))
        if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,18}", value.strip()):
            ids[value.strip()] += 1
    return frozenset(user_id for user_id, count in ids.items() if count == 1)


def okr_viewer_ids() -> set[str]:
    admins = {normalize_user_id(user_id) for user_id in ACCESS_ADMIN_USER_IDS}
    configured = okr_data.allowed_viewers(os.environ.get("SGSN_OKR_ALLOWED_USER_IDS", "")) or admins
    admitted = load_allowed_users() | admins
    refreshed_at, employees = _okr_employee_registry_snapshot
    if time.monotonic() - refreshed_at >= _OKR_EMPLOYEE_REGISTRY_TTL:
        employees = frozenset()
    return admitted & (configured | employees)


def okr_dashboard_viewer_ids() -> set[str]:
    global _okr_employee_registry_snapshot
    try:
        employees = _okr_ditable_employee_ids()
    except Exception as error:
        # Keep the existing explicitly approved audience if the registry is unavailable.
        # Never log row contents, endpoint credentials, or IDs.
        print(f"OKR employee access refresh unavailable: {type(error).__name__}", file=sys.stderr)
        employees = frozenset()
    _okr_employee_registry_snapshot = (time.monotonic(), employees)
    return okr_viewer_ids()


def main_buttons(target: dict) -> list[list[tuple[str, str]]]:
    buttons = [
        [("💬 Онлайн консультант", "consultant")],
        [EMPLOYEE_ID_BUTTON],
        [("🏖️ График отпусков", "vacation")],
        [("📄 Работа с PDF", "pdf_tools")],
        [POLLS_BUTTON],
    ]
    if not target.get("chat_id") or target.get("_private_chat"):
        if EXCEL_TOOLS_ENABLED:
            buttons.insert(4, [("📊 Работа с Excel", "excel_tools")])
        buttons.append([("🏗️ Кабинет инспектора", "inspector")])
        buttons.append([("📋 Контроль исполнения", "assignment_control")])
        if can_view_okr(target) and (okr_link := okr_data.mini_app_link()):
            buttons.append([("📈 ОКР службы", "okr_open" if okr_storage.configured_storage() else okr_link)])
    if can_access_administrative(target):
        buttons.insert(0, [ADMINISTRATIVE_BUTTON])
    return buttons


def inspector_buttons() -> list[list[tuple[str, str]]]:
    return [[("🏢 Мои объекты", "inspector_objects")], [INSPECTOR_CHECKS_BUTTON], [("🏠 Главное меню", "main")]]


def assignment_response(client: ditable.Ditable, user_id: str, choice: AssignmentRequest
                        ) -> tuple[str, KeyboardRows, assignment_menu.Pending]:
    if choice.action == "assignments:dashboard" and assignments.dashboard_ready():
        _, tasks = assignments.load(client, user_id)
        launch = MiniAppLaunch(okr_data.mini_app_username(), assignments.dashboard_launch(user_id, TOKEN, tasks))
        return "Дашборд поручений. Ссылка действует 3 минуты.", [
            [("📊 Открыть дашборд", launch)], [("🔄 Обновить ссылку", "assignments:dashboard")], nav_buttons("assignment_control"),
        ], ""
    return assignment_menu.response(client, user_id, choice, TOKEN)


def run_assignment_request(target: dict, sess: Session, choice: AssignmentRequest) -> None:
    if sess.assignment_request is not choice or not is_allowed(target):
        return
    pending = ""
    rows = [nav_buttons("assignment_control")]
    opened = False
    try:
        message, rows, pending = assignment_response(
            ditable.Ditable(assignments.configured_token()), normalize_user_id(target["user_id"]), choice,
        )
        opened = True
        if not pending and choice.action.startswith((
                "assignments:publish:", "assignments:confirm:", "assignments:new:confirm:",
        )):
            assignment_notices_changed.set()
    except PermissionError:
        message = "Проверьте доступ к поручению и привязку MAX ID в базе. Для регистрации нажмите «Получить ID»."
        rows = [[EMPLOYEE_ID_BUTTON], *rows]
    except assignment_reports.WorkflowError as error:
        message = str(error)
    except ditable.LinkedRowUncertain:
        message = "ДИТейбл не подтвердил запись. Проверьте поручение перед повторной отправкой."
    except Exception as error:
        print(f"Assignments error: {type(error).__name__}", file=sys.stderr)
        message = "Нет подтверждения от ДИТейбла. Проверьте поручение перед повторной попыткой."
    obsolete = ""
    with menu_lock:
        if sess.assignment_request is choice and is_allowed(target):
            sess.assignment_pending = pending
            sess.assignment_request = None
            reuse_notice = bool(opened and choice.notice_message_id and not sess.menu_message_id)
            if reuse_notice:
                # A restart during rollout may predate any stored menu.
                # Reuse the clicked notification while establishing the first saved card.
                sess.menu_message_id = choice.notice_message_id
                displayed = safe_show_menu(target, message, rows)
                if displayed and sess.menu_message_id == choice.notice_message_id:
                    remember_menu(target, sess, choice.notice_message_id)
                elif not displayed:
                    sess.menu_message_id = None
            else:
                displayed = safe_show_menu(target, message, rows)
            if displayed and opened and not reuse_notice and choice.notice_message_id != sess.menu_message_id:
                obsolete = choice.notice_message_id
    if obsolete:
        remove_or_resolve_message(obsolete, "Карточка открыта.")


def assignment_worker() -> None:
    while True:
        target, sess, choice = assignment_queue.get()
        try:
            run_assignment_request(target, sess, choice)
        finally:
            if sess.assignment_request is choice:
                sess.assignment_request = None
            assignment_queue.task_done()


def assignment_registry_worker() -> None:
    client = ditable.Ditable(assignments.configured_token())
    while True:
        assignment_registry_changed.clear()
        try:
            admitted = load_allowed_users() | {normalize_user_id(item) for item in ACCESS_ADMIN_USER_IDS}
            count = assignments.sync_employee_ids(client, employee_registry.registered_rows()[1:], admitted)
            if count:
                print(f"Assignments: synchronized MAX IDs for {count} employees", file=sys.stderr)
                assignment_notices_changed.set()
        except Exception as error:
            print(f"Assignments employee sync error: {type(error).__name__}", file=sys.stderr)
        assignment_registry_changed.wait(60)


def clean_previous_assignment_notice(base: str, user_id: str, notice: assignment_notices.Notice,
                                      response: dict) -> None:
    try:
        mid = message_id(response)
        if mid and (previous := assignment_notices.remember_message(base, user_id, notice, mid)):
            with menu_lock:
                if previous != get_session({"user_id": user_id}).menu_message_id:
                    remove_or_resolve_message(previous, "Уведомление обновлено.")
    except Exception as error:
        print(f"Assignments notice cleanup unavailable: {type(error).__name__}", file=sys.stderr)


def assignment_notice_worker() -> None:
    client = ditable.Ditable(assignments.configured_token())
    assignment_notices.recover()
    while True:
        assignment_notices_changed.clear()
        try:
            assignment_roster.synchronize(client)
        except Exception as error:
            print(f"Assignments roster unavailable: {type(error).__name__}", file=sys.stderr)
        try:
            if assignments.groups_enabled() and client._card_names(assignments.TASKS).get(assignments.TASK_NUMBER):
                assignment_details.refresh(client)
        except Exception as error:
            print(f"Assignments details unavailable: {type(error).__name__}", file=sys.stderr)
        try:
            admitted = load_allowed_users() | {normalize_user_id(uid) for uid in ACCESS_ADMIN_USER_IDS}
            assignment_notices.deliver(client, admitted, is_allowed, send_text, on_sent=clean_previous_assignment_notice)
        except Exception as error:
            print(f"Assignments notices unavailable: {type(error).__name__}", file=sys.stderr)
        assignment_notices_changed.wait(60)


def show_inspector_periods(target: dict, kind: str, year: int) -> None:
    periods = inspector_registry.periods(kind, year)
    options = [
        (period.label if kind == "year" else period.label.rsplit(" ", 1)[0], f"inspector_report:{kind}:{year}:{index}")
        for index, period in enumerate(periods)
    ]
    columns = 3 if kind == "month" else 2
    buttons = [options[index:index + columns] for index in range(0, len(options), columns)]
    years = [
        (f"{arrow} {other}", f"inspector_period:{kind}:{other}")
        for other, arrow in ((year - 1, "←"), (year + 1, "→"))
        if date.min.year <= other <= date.max.year
    ]
    show_menu(target, f"Мои проверки — {year}\nВыберите период.", [
        *buttons, years, nav_buttons("inspector_checks"),
    ])


def show_inspector_objects(
    target: dict, objects: list[inspector_registry.InspectorObject], page: int = 0, *, notice: str = "",
) -> None:
    page_size = 5
    page = min(page, max(0, (len(objects) - 1) // page_size))
    start = page * page_size
    if not objects:
        safe_show_menu(target, "В реестре пока нет объектов с вашим ФИО в поле ответственного инспектора.", inspector_buttons())
        return
    lines = [f"Мои объекты — {len(objects)}"]
    if notice:
        lines.append(notice)
    for index, obj in enumerate(objects[start:start + page_size], start=1 + start):
        lines.extend(["", f"{index}. {obj.name[:350]}"])
        if obj.organization:
            lines.append(f"Организация — {obj.organization[:180]}")
        if obj.status:
            lines.append(f"Статус — {obj.status[:100]}")
    pages = []
    if page:
        pages.append(("⬅️ Предыдущие", f"inspector_page:{page - 1}"))
    if start + page_size < len(objects):
        pages.append(("➡️ Следующие", f"inspector_page:{page + 1}"))
    buttons = [[INSPECTOR_CHECKS_BUTTON], nav_buttons("inspector")]
    safe_show_menu(target, "\n".join(lines), ([pages] if pages else []) + buttons)


def handle_inspector(target: dict, sess: Session, action: str) -> None:
    if target.get("chat_id") and not target.get("_private_chat"):
        send_text(target, "Откройте кабинет инспектора в личном чате с ботом.")
        return
    if not is_allowed(target):
        return
    sess.step = ""
    sess.consultation = None
    if action == "inspector":
        sess.inspector_request = None
        show_menu(target, "Кабинет инспектора", inspector_buttons())
        return
    user_id = normalize_user_id(target["user_id"])
    name = inspector_registry.confirmed_name(user_id)
    if not name:
        sess.inspector_request = None
        show_menu(target, "Для кабинета привяжите ФИО к своему MAX ID через «Получить ID».", [[EMPLOYEE_ID_BUTTON], nav_buttons("inspector")])
        return
    pending = sess.inspector_request
    if action == "inspector_checks":
        sess.inspector_request = None
        year = datetime.now(ZoneInfo("Asia/Yekaterinburg")).year
        options = [(label, f"inspector_period:{kind}:{year}") for kind, label in inspector_registry.PERIOD_LABELS.items()]
        show_menu(target, "Мои проверки\nВыберите период для отчёта.", [options[:2], options[2:], nav_buttons("inspector")])
        return
    period = None
    if action.startswith(("inspector_period:", "inspector_report:")):
        match = re.fullmatch(r"inspector_(period|report):(month|quarter|half|year):(\d{1,4})(?::(\d{1,2}))?", action)
        if not match or not int(match[3]):
            return
        kind, year = match[2], int(match[3])
        if match[1] == "period" and match[4] is None:
            sess.inspector_request = None
            show_inspector_periods(target, kind, year)
            return
        options = inspector_registry.periods(kind, year)
        if match[1] != "report" or match[4] is None or int(match[4]) >= len(options):
            return
        period = options[int(match[4])]
    if pending and pending.user_id == user_id and pending.objects is None:
        return
    if action.startswith("inspector_page:"):
        page = action.partition(":")[2]
        if pending and pending.user_id == user_id and pending.name == name and pending.objects is not None and re.fullmatch(r"\d{1,5}", page):
            show_inspector_objects(target, pending.objects, int(page))
            return
    request = InspectorRequest(user_id, name, period)
    sess.inspector_request = request
    progress = (
        f"Готовлю Excel и PDF. {period.label}. Это может занять несколько минут."
        if period else "Загружаю ваши объекты и готовлю Excel и PDF."
    )
    safe_show_menu(target, progress, [nav_buttons("inspector")])
    try:
        inspector_queue.put_nowait((target, sess, request))
    except queue.Full:
        sess.inspector_request = None
        show_menu(target, "Сейчас реестр занят. Попробуйте через минуту.", inspector_buttons())


def inspector_worker() -> None:
    while True:
        target, sess, inspector = inspector_queue.get()
        objects = None
        period = inspector.period

        def can_deliver() -> bool:
            if sess.inspector_request is not inspector or not is_allowed(target):
                return False
            try:
                return inspector_registry.confirmed_name(inspector.user_id) == inspector.name
            except sqlite3.Error:
                return False

        try:
            if not can_deliver():
                continue
            client = inspector_registry.connect()
            objects = inspector_registry.load_objects(client, inspector.name)
            if period:
                rows, undated = inspector_registry.checks_in_period(inspector_registry.check_rows(client, objects), period)
                title = f"Мои проверки · {period.label}"
                caption = f"{title}\nПроверок в отчёте — {len(rows) - 1}."
                if undated:
                    caption += f"\nСтрок без определённого периода — {undated}."
                stem = f"inspections_{period.start}_{period.end}"
                widths = [52, 33, 18, 30, 40, 35, 25, 45]
            else:
                rows = inspector_registry.object_rows(objects)
                title = "Мои объекты"
                caption = f"{title} · {len(objects)}"
                stem = "inspector-objects"
                widths = [8, 65, 38, 27, 18]
            if not can_deliver():
                continue
            if period or objects:
                with tempfile.TemporaryDirectory(prefix="sgsn-inspector-") as temp:
                    path = Path(temp) / stem
                    xlsx, pdf = path.with_suffix(".xlsx"), path.with_suffix(".pdf")
                    write_xlsx(
                        xlsx, rows, column_widths=widths, hyperlink_column=7 if period else None,
                        sheet_name=period.label if period else title,
                    )
                    write_inspector_pdf(pdf, rows, caption, widths, hyperlink_column=7 if period else None)
                    if can_deliver():
                        if period:
                            upload_and_send_files(target, [pdf], f"📄 PDF · {caption}", can_deliver=can_deliver)
                            upload_and_send_files(target, [xlsx], f"📊 Excel · {title}", can_deliver=can_deliver)
                        else:
                            upload_and_send_files(target, [xlsx, pdf], caption, can_deliver=can_deliver)
            with menu_lock:
                if can_deliver():
                    if period:
                        safe_show_menu(target, "Кабинет инспектора", inspector_buttons())
                    else:
                        inspector.objects = objects
                        show_inspector_objects(target, objects)
        except Exception as exc:
            print(f"Inspector registry error: {type(exc).__name__}", file=sys.stderr)
            with menu_lock:
                if can_deliver():
                    message = str(exc) if isinstance(exc, inspector_registry.RegistryError) else "Не удалось подготовить отчёт. Попробуйте чуть позже."
                    if objects and not period:
                        inspector.objects = objects
                        show_inspector_objects(target, objects, notice=message)
                    else:
                        safe_show_menu(target, message, inspector_buttons())
        finally:
            if sess.inspector_request is inspector and inspector.objects is None:
                sess.inspector_request = None
            inspector_queue.task_done()


def handle_vacation(target: dict, sess: Session, action: str) -> None:
    if target.get("chat_id") and not target.get("_private_chat"):
        send_text(target, "График отпусков доступен в личном чате с ботом.")
        return
    user_id = normalize_user_id(target["user_id"])
    command, _, arguments = action.partition(" ")
    if command in {"vacation", "/vacation"}:
        sess.step = ""
        sess.consultation = None
        try:
            text = vacation_schedule.employee_message(user_id)
        except FileNotFoundError:
            text = "График отпусков пока не загружен."
        show_menu(target, text, [[("🏠 Главное меню", "main")]])
        return
    if not is_admin(user_id):
        send_text(target, "Команда доступна администратору.")
        return
    recipient, _, name = arguments.strip().partition(" ")
    if recipient == "me":
        recipient = user_id
    if not re.fullmatch(r"[0-9]+", recipient) or (command == "/vacation_link" and not name.strip()):
        send_text(target, "Привязка: /vacation_link MAX_ID Фамилия Имя Отчество\nСвоя учётная запись: /vacation_link me Фамилия Имя Отчество\nОтвязка: /vacation_unlink MAX_ID")
        return
    if command == "/vacation_unlink":
        if vacation_schedule.unlink_employee(recipient):
            send_text(target, f"Привязка к графику отпусков удалена для MAX ID {recipient}.")
        else:
            send_text(target, "Такой привязки нет.")
        return
    try:
        linked_name = vacation_schedule.link_employee(recipient, name)
    except FileNotFoundError:
        send_text(target, "График отпусков пока не загружен.")
    except ValueError as error:
        send_text(target, str(error))
    else:
        send_text(target, f"Привязка сохранена: {linked_name}, MAX ID {recipient}.")


def handle_employee_registry(target: dict, sess: Session, text: str, payload: str, callback_id: str) -> bool:
    action = payload or text
    command = action in {"employee_id", "/myid", "employee_cancel", "/employee_roster", "/employees"}
    if not target.get("user_id") or (target.get("chat_id") and not target.get("_private_chat")):
        if command:
            safe_ack_callback(callback_id)
            send_text(target, "Откройте личный чат с ботом.")
        return command
    user_id = normalize_user_id(target["user_id"])
    now = int(time.time())
    if not command and not sess.employee_input and not employee_registry.registration_pending(user_id, now):
        return False
    if command:
        safe_ack_callback(callback_id)
    elif payload or callback_id or text.startswith("/") or contact_from_target(target):
        sess.employee_input = ""
        employee_registry.cancel_registration(user_id)
        return False

    if action in {"/employee_roster", "/employees"} or sess.employee_input == "roster":
        if not is_admin(target["user_id"]):
            sess.employee_input = ""
            send_text(target, "Команда доступна администратору.")
            return True

    if action in {"employee_id", "/myid", "/employee_roster"} and sess.step == "consultant":
        sess.step = ""
        sess.consultation = None

    if action == "/employees":
        sess.employee_input = ""
        employee_registry.cancel_registration(user_id)
        with tempfile.TemporaryDirectory() as output:
            path = Path(output) / "employees.xlsx"
            write_xlsx(path, employee_registry.comparison_rows())
            upload_and_send_file(target, path, "MAX ID сотрудников и результаты сверки")
    elif action == "/employee_roster":
        employee_registry.cancel_registration(user_id)
        sess.employee_input = "roster"
        show_menu(target, "Пришлите актуальный список одним сообщением. Одно ФИО на строку. Список заменит предыдущий.", EMPLOYEE_CANCEL_BUTTONS)
    elif action in {"employee_id", "/myid"}:
        sess.employee_input = ""
        employee_registry.begin_registration(user_id, now)
        remember_menu(target, sess, message_id(send_text(
            target,
            "Напишите фамилию, имя и отчество как в списке сотрудников. При совпадении бот сохранит ФИО вместе с вашим MAX ID.",
            EMPLOYEE_CANCEL_BUTTONS,
        )))
    elif action == "employee_cancel":
        sess.employee_input = ""
        employee_registry.cancel_registration(user_id)
        if is_allowed(target):
            show_menu(target, "Ввод отменён.", main_buttons(target))
        else:
            send_contact_request(target)
    elif sess.employee_input == "roster":
        try:
            count = employee_registry.replace_roster(text)
        except ValueError as error:
            show_menu(target, str(error), EMPLOYEE_CANCEL_BUTTONS)
            return True
        sess.employee_input = ""
        show_menu(target, f"Список сохранён. Записей: {count}. Таблица сверки: /employees", main_buttons(target))
        assignment_registry_changed.set()
    else:
        try:
            name = employee_registry.save_registration(user_id, text)
        except ValueError as error:
            remember_menu(target, sess, message_id(send_text(target, str(error), EMPLOYEE_CANCEL_BUTTONS)))
            return True
        assignment_registry_changed.set()
        if is_allowed(target):
            buttons = main_buttons(target)
        else:
            buttons = [[EMPLOYEE_ID_BUTTON], [POLLS_BUTTON]]
            if can_access_administrative(target):
                buttons.insert(0, [ADMINISTRATIVE_BUTTON])
        result = f"Данные сохранены. ФИО совпало со списком.\nФИО: {name}\nВаш MAX ID: {user_id}"
        remember_menu(target, sess, message_id(send_text(target, result, buttons)))
    return True


def administrative_buttons() -> list[list[tuple[str, str]]]:
    return [
        [("🔍 Найти дело по номеру", "case_lookup")],
        [("🔔 Мои подписки на дела", "case_watches")],
        [("📆 Выгрузка текущей недели", "period_current")],
        [("📊 Выгрузка за месяц", "month")],
        [("📅 Выбрать период", "period"), ("📌 Статус выгрузки", "status")],
        [("❌ Отмена", "cancel")],
        [("🏠 Главное меню", "main")],
    ]


def nav_buttons(back: str = "main") -> list[tuple[str, str]]:
    return [("⬅️ Назад", back), ("🏠 Главное меню", "main")]


def queue_case_lookup(target: dict, sess: Session, text: str) -> None:
    if sess.case_lookup is not None:
        send_text(target, "Поиск ещё идёт.")
        return
    buttons = [nav_buttons("administrative")]
    try:
        lookup = CaseLookup(case_search.canonical_number(text))
    except ValueError as exc:
        show_menu(target, str(exc), buttons)
        return
    sess.case_lookup = lookup
    sess.case_choices.clear()
    safe_show_menu(target, f"Ищу дело № {lookup.number} в судах ЯНАО.", buttons)
    try:
        case_lookup_queue.put_nowait((target, sess, lookup))
    except queue.Full:
        sess.case_lookup = None
        show_menu(target, "Поиск сейчас занят. Повторите запрос чуть позже.", buttons)


def case_lookup_worker() -> None:
    timezone = ZoneInfo("Asia/Yekaterinburg")
    while True:
        target, sess, lookup = case_lookup_queue.get()
        try:
            if sess.case_lookup is not lookup or not can_access_administrative(target):
                continue
            buttons = []
            choices = {}
            try:
                result = case_search.find(lookup.number, datetime.now(timezone))
                text = case_search.format_result(lookup.number, result)
                for i, match in enumerate(result.matches, start=1):
                    label = "📄 Открыть карточку" if len(result.matches) == 1 else f"📄 Открыть карточку {i}"
                    token = uuid.uuid4().hex[:16]
                    choices[token] = (lookup.number, match)
                    follow = "🔔 Следить за делом" if len(result.matches) == 1 else f"🔔 Следить за делом {i}"
                    buttons.append([(label, match.url), (follow, f"case_watch:{token}")])
            except Exception as exc:
                print(f"Court case lookup error: {type(exc).__name__}", file=sys.stderr)
                text = "Не удалось завершить поиск. Повторите запрос чуть позже."
            with menu_lock:
                if sess.case_lookup is lookup and can_access_administrative(target):
                    sess.case_choices = choices
                    safe_show_menu(target, text, [*buttons, nav_buttons("administrative")])
        finally:
            if sess.case_lookup is lookup:
                sess.case_lookup = None
            case_lookup_queue.task_done()


def show_case_watches(target: dict, page: int = 0, notice: str = "") -> None:
    watches = case_tracking.subscriptions(normalize_user_id(target["user_id"]), page)
    buttons = []
    lines = [notice, ""] if notice else []
    if not watches:
        lines.append("Подписок на дела пока нет. Найдите дело и нажмите «Следить за делом».")
    else:
        lines.append("Мои подписки на дела")
    for i, watch in enumerate(watches[:case_tracking.PAGE_SIZE], start=page * case_tracking.PAGE_SIZE + 1):
        lines.append(f"{i}. № {watch['number']} — {court_name(watch['host'])}")
        buttons.append([(f"📄 Карточка {i}", watch["url"]), (f"🔕 Отписаться {i}", f"case_unwatch:{watch['id']}")])
    pages = []
    if page:
        pages.append(("⬅️ Предыдущие", f"case_watches:{page - 1}"))
    if len(watches) > case_tracking.PAGE_SIZE:
        pages.append(("➡️ Следующие", f"case_watches:{page + 1}"))
    if pages:
        buttons.append(pages)
    show_menu(target, "\n".join(lines), [*buttons, nav_buttons("administrative")])


def case_tracking_worker() -> None:
    timezone = ZoneInfo("Asia/Yekaterinburg")
    while True:
        try:
            case_tracking.check_due(datetime.now(timezone), read_user_ids(ADMINISTRATIVE_USERS_FILE))
            for _ in range(10):
                notice = case_tracking.claim_notification(int(time.time()))
                if notice is None:
                    break
                target = {"user_id": int(notice["user_id"])}
                if not can_access_administrative(target):
                    case_tracking.delete_notification(notice["id"])
                    continue
                try:
                    response = send_text(target, notice["text"], [[("📄 Открыть карточку", notice["url"])]])
                    if response.get("success") is not False:
                        case_tracking.delete_notification(notice["id"])
                except urllib.error.HTTPError as exc:
                    if exc.code in {400, 403, 404}:
                        case_tracking.delete_notification(notice["id"])
                except Exception as exc:
                    print(f"Case tracking delivery error: {type(exc).__name__}", file=sys.stderr)
        except Exception as exc:
            print(f"Case tracking error: {type(exc).__name__}", file=sys.stderr)
        time.sleep(60)


def period_buttons() -> list[list[tuple[str, str]]]:
    return [[("📆 Текущая неделя", "period_current"), ("📊 Прошлая неделя", "week")], [("✏️ Свой период", "period_custom")], nav_buttons("administrative")]


def court_buttons(prefix: str) -> list[list[tuple[str, str]]]:
    rows = [[("🏛 Все суды", f"{prefix}:all")]]
    rows += [[(name.replace(" городской суд", ""), f"{prefix}:{host}")] for host, name in COURTS.items()]
    rows.append(nav_buttons("period"))
    return rows


def confirm_buttons() -> list[list[tuple[str, str]]]:
    return [[("✅ Запустить выгрузку", "run_confirm")], [("📅 Изменить период", "period"), ("🏛 Изменить суд", "choose_court")], [("🏠 Главное меню", "main")]]


def last_full_week(today: date | None = None) -> tuple[date, date]:
    today = today or date.today()
    this_monday = today - timedelta(days=today.weekday())
    start = this_monday - timedelta(days=7)
    return start, start + timedelta(days=6)


def last_full_month(today: date | None = None) -> tuple[date, date]:
    first_this_month = (today or date.today()).replace(day=1)
    end = first_this_month - timedelta(days=1)
    return end.replace(day=1), end


def current_week(today: date | None = None) -> tuple[date, date]:
    today = today or datetime.now(ZoneInfo("Asia/Yekaterinburg")).date()
    start = today - timedelta(days=today.weekday())
    return start, start + timedelta(days=6)


def parse_ru_date(text: str) -> date | None:
    text = text.strip()
    for fmt in ("%d.%m.%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    return None


def private_menu_user(target: dict) -> str:
    if target.get("user_id") and (not target.get("chat_id") or target.get("_private_chat")):
        return normalize_user_id(target["user_id"])
    return ""


def session_key(target: dict) -> str:
    return private_menu_user(target) or f"chat:{target['chat_id']}"


def get_session(target: dict) -> Session:
    key = session_key(target)
    with menu_lock:
        if key not in sessions:
            mid = employee_registry.chat_menu(private_menu_user(target))
            sessions[key] = Session(menu_message_id=mid)
        return sessions[key]


def remember_menu(target: dict, sess: Session, mid: str | None) -> None:
    if isinstance(mid, str) and mid:
        with menu_lock:
            sess.menu_message_id = mid
            employee_registry.save_chat_menu(private_menu_user(target), mid)


def rows_count(csv_path: Path) -> int:
    if not csv_path.exists():
        return 0
    with csv_path.open(encoding="utf-8-sig", errors="replace") as f:
        return max(0, sum(1 for _ in f) - 1)


def start_job(target: dict, start: date, end: date, court: str | None, *, saved_report: weekly_reports.Report | None = None) -> Job:
    if (end - start).days + 1 > MAX_DAYS:
        raise ValueError(f"Период слишком большой. Максимум: {MAX_DAYS} дней.")
    job_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    outdir = saved_report.outdir if saved_report else OUTPUT_ROOT / "bot" / job_id
    job = Job(job_id, target, start, end, court, outdir, saved_report=saved_report)
    jobs[job_id] = job
    get_session(target).last_job = job_id
    (report_delivery_queue if saved_report else job_queue).put(job)
    return job


def court_name(host: str | None) -> str:
    return COURTS.get(host, "Все суды ЯНАО") if host else "Все суды ЯНАО"


def show_confirm(target: dict, sess: Session) -> None:
    period = f"Период: {sess.date_from:%d.%m.%Y}-{sess.date_to:%d.%m.%Y}\nСуд: {court_name(sess.court)}"
    saved = weekly_reports.find(OUTPUT_ROOT, sess.date_from, sess.date_to, sess.court, set(COURTS))
    if saved:
        completed = datetime.fromtimestamp(saved.completed_ns / 1_000_000_000, ZoneInfo("Asia/Yekaterinburg"))
        text = f"Выгрузка уже готова\n{period}\nСобрана {completed:%d.%m.%Y в %H:%M}. Записей — {saved.rows}."
        if saved.partial:
            text += "\nПри сборе были ошибки. Подробности в логе выгрузки."
        buttons = [[WEEK_DOWNLOAD_BUTTON], [("🔄 Собрать заново", "week_refresh")], *confirm_buttons()[1:]]
        show_menu(target, text, buttons)
    else:
        show_menu(target, f"Проверьте параметры:\n{period}", confirm_buttons())


def handle_export_request(target: dict, sess: Session, action: str) -> None:
    status_buttons = [[("📌 Статус выгрузки", "status")], nav_buttons("administrative")]
    last_job = jobs.get(sess.last_job or "")
    if sess.step == "running" and (last_job is None or last_job.status in {"queued", "running"}):
        show_menu(target, "Выгрузка уже выполняется.", status_buttons)
        return
    start, end = sess.date_from, sess.date_to
    if start is None or end is None:
        sess.step = "period"
        show_menu(target, "Сначала выберите период выгрузки.", period_buttons())
        return
    if action != "run_confirm" and not weekly_reports.is_week(start, end):
        show_confirm(target, sess)
        return
    saved = None
    if action != "week_refresh":
        saved = weekly_reports.find(OUTPUT_ROOT, start, end, sess.court, set(COURTS))
    if action == "week_download" and saved is None:
        show_menu(target, "Готовой выгрузки больше нет. Можно собрать новую.", confirm_buttons())
        return
    if saved is None and weekly_reports.is_week(start, end):
        for job in jobs.values():
            if (job.date_from, job.date_to, job.court) == (start, end, sess.court) and job.saved_report is None and job.status in {"queued", "running"}:
                sess.last_job = job.id
                sess.step = "running"
                show_menu(target, "Выгрузка за эту неделю и суд уже собирается. Готовый отчёт можно получить через статус выгрузки.", status_buttons)
                return
    with menu_lock:
        try:
            if saved:
                start_job(target, start, end, sess.court, saved_report=saved)
                text = "Отправляю готовую выгрузку."
            else:
                job = start_job(target, start, end, sess.court)
                text = f"Принял, собираю отчет за {job.date_from:%d.%m.%Y}-{job.date_to:%d.%m.%Y}. Суд: {court_name(job.court)}. Это может занять несколько минут."
            sess.step = "running"
            show_menu(target, text, status_buttons)
        except ValueError as exc:
            show_menu(target, str(exc), administrative_buttons())


def save_weekly_chat(target: dict) -> bool:
    recipient = target.get("chat_id") or target.get("user_id")
    if not recipient:
        return False
    WEEKLY_CHAT_ID_FILE.parent.mkdir(parents=True, exist_ok=True)
    prefix = "chat" if target.get("chat_id") else "user"
    WEEKLY_CHAT_ID_FILE.write_text(f"{prefix}:{recipient}", encoding="utf-8")
    return True


def done_message(job: Job) -> str:
    text = f"Готово. Суд: {court_name(job.court)}. Найдено записей: {job.rows}."
    if job.rows == 0 and job.date_to > date.today():
        text += " Часть периода в будущем, расписание могло быть еще не опубликовано."
    return text


def send_export_files(target: dict, outdir: Path) -> int:
    sent = 0
    for name, caption in REPORT_FILES:
        path = outdir / name
        if path.exists() and can_access_administrative(target):
            try:
                upload_and_send_file(target, path, caption)
                sent += 1
            except Exception as exc:
                print(f"file upload error {path}: {exc}", file=sys.stderr)
    log = outdir / "run_log.csv"
    if log.exists() and log.stat().st_size > 64 and can_access_administrative(target):
        try:
            upload_and_send_file(target, log, "Лог выполнения")
        except Exception as exc:
            print(f"log upload error {log}: {exc}", file=sys.stderr)
    return sent


def report_delivery_worker() -> None:
    while True:
        job = report_delivery_queue.get()
        job.status = "running"
        try:
            if not can_access_administrative(job.target):
                continue
            report = job.saved_report
            with tempfile.TemporaryDirectory(prefix="sgsn-week-") as temp:
                outdir = Path(temp)
                weekly_reports.copy_files(report, outdir, [*(name for name, _ in REPORT_FILES), "run_log.csv"])
                if not send_export_files(job.target, outdir):
                    raise ValueError("Не удалось отправить сохранённую выгрузку. Попробуйте ещё раз.")
            job.rows = report.rows
            job.status = "done"
            if can_access_administrative(job.target):
                text = f"Готовая выгрузка за {job.date_from:%d.%m.%Y}–{job.date_to:%d.%m.%Y}. Суд — {court_name(job.court)}. Записей — {job.rows}."
                safe_show_menu(job.target, text, administrative_buttons())
        except Exception as exc:
            job.status = "error"
            job.error = str(exc)
            if can_access_administrative(job.target):
                safe_show_menu(job.target, f"Выгрузку не удалось отправить. {job.error[:800]}", administrative_buttons())
        finally:
            if not can_access_administrative(job.target):
                job.status = "cancelled"
            report_delivery_queue.task_done()


def worker() -> None:
    while True:
        job = job_queue.get()
        job.status = "running"
        try:
            if not can_access_administrative(job.target):
                job.status = "cancelled"
                continue
            cmd = [
                sys.executable,
                "sud_export.py",
                "--from",
                job.date_from.isoformat(),
                "--to",
                job.date_to.isoformat(),
                "--outdir",
                str(job.outdir),
                "--timeout",
                str(HTTP_TIMEOUT_SECONDS),
                "--sort-by-lawyer",
            ]
            if job.court:
                cmd += ["--court", job.court]
            result = subprocess.run(cmd, text=True, capture_output=True, timeout=EXPORT_TIMEOUT_SECONDS)
            if result.returncode not in (0, 2):
                raise RuntimeError((result.stderr or result.stdout).strip())
            if not can_access_administrative(job.target):
                job.status = "cancelled"
                continue
            match = re.search(r"rows=(\d+)", result.stdout)
            job.rows = int(match.group(1)) if match else rows_count(job.outdir / "report.csv")
            try:
                weekly_reports.record(job.outdir, job.date_from, job.date_to, job.court, job.rows)
            except (OSError, ValueError) as exc:
                print(f"weekly report metadata error: {exc}", file=sys.stderr)
            job.status = "done"
            send_export_files(job.target, job.outdir)
            safe_show_menu(job.target, f"{done_message(job)} Можно запускать новую выгрузку.", administrative_buttons())
        except Exception as exc:
            job.status = "error"
            job.error = str(exc)
            if not can_access_administrative(job.target):
                job.status = "cancelled"
                continue
            safe_show_menu(job.target, f"Выгрузка не завершилась: {job.error[:1000]}", [[("📌 Статус выгрузки", "status")], [("🏠 Главное меню", "main")]])
            log = job.outdir / "run_log.csv"
            if log.exists():
                try:
                    upload_and_send_file(job.target, log, "Лог выполнения")
                except Exception as log_exc:
                    print(f"log upload error {log}: {log_exc}", file=sys.stderr)
        finally:
            job_queue.task_done()


def extract_event(update: dict) -> tuple[dict, str, str, str, str]:
    event = update.get("message_callback") or {}
    callback = update.get("callback") or event.get("callback") or event
    message = update.get("message") or event.get("message") or update.get("message_created", {}).get("message") or {}
    body = message.get("body") or {}
    text = body.get("text") or message.get("text") or ("/start" if update.get("update_type") == "bot_started" else "")
    payload = callback.get("payload") or ""
    callback_id = callback.get("callback_id") or ""
    source_message_id = (
        body.get("mid")
        or body.get("message_id")
        or message.get("mid")
        or message.get("message_id")
        or callback.get("message_id")
        or update.get("message_id")
        or ""
    )
    chat = message.get("chat") or message.get("recipient") or callback.get("chat") or {}
    user = callback.get("user") or update.get("user") or message.get("sender") or message.get("user") or {}
    target = {}
    chat_id = chat.get("chat_id") or message.get("chat_id") or callback.get("chat_id") or update.get("chat_id")
    user_id = user.get("user_id") or message.get("user_id") or callback.get("user_id") or update.get("user_id")
    if chat_id:
        target["chat_id"] = chat_id
        if chat.get("chat_type") == "dialog":
            target["_private_chat"] = True
    if user_id:
        target["user_id"] = user_id
    contact = message.get("contact") or body.get("contact") or update.get("contact")
    attachments = body.get("attachments")
    if isinstance(attachments, list):
        files = []
        for attachment in attachments:
            if not isinstance(attachment, dict):
                continue
            if not contact and attachment.get("type") == "contact":
                contact = attachment.get("payload")
            if not (payload or callback_id) and attachment.get("type") == "file":
                files.append(attachment)
        if files:
            target["_files"] = files
    if isinstance(contact, dict):
        target["_contact"] = contact
    return target, text.strip(), payload.strip(), callback_id, str(source_message_id).strip()


def handle(target: dict, text: str, payload: str = "", callback_id: str = "", source_message_id: str = "") -> None:
    if not target.get("user_id") and not target.get("chat_id"):
        return
    sess = get_session(target)
    action = payload or text
    acked = False
    if callback_id:
        now = time.time()
        for old_id, seen_at in list(processed_callbacks.items()):
            if now - seen_at > CALLBACK_TTL_SECONDS:
                processed_callbacks.pop(old_id, None)
        if callback_id in processed_callbacks:
            safe_ack_callback(callback_id)
            return
        processed_callbacks[callback_id] = now
    if handle_access_decision(target, action, callback_id, source_message_id):
        return
    if callback_id and payload.startswith("poll_vote:"):
        vote_match = re.fullmatch(r"poll_vote:([0-9a-f]{32}):([0-9])", payload)
        vote_result = None
        if not vote_match or not target.get("user_id") or (target.get("chat_id") and not target.get("_private_chat")):
            reply = "Откройте опрос в личном чате с ботом."
        else:
            vote_result = polls.vote(vote_match[1], normalize_user_id(target["user_id"]), int(vote_match[2]))
            reply = vote_result.value
        try:
            answer_callback(callback_id, reply)
        except Exception as exc:
            print(f"Poll callback error: {type(exc).__name__}", file=sys.stderr)
        if source_message_id and vote_result in {polls.VoteResult.ACCEPTED, polls.VoteResult.ALREADY_RECORDED}:
            if source_message_id == sess.menu_message_id:
                safe_show_menu(target, reply, POLL_MENU_BUTTONS)
            else:
                remove_or_resolve_message(source_message_id, reply)
        return
    if handle_employee_registry(target, sess, text, payload, callback_id):
        sess.poll_draft = None
        sess.inspector_request = None
        sess.assignment_request = None
        sess.assignment_pending = ""
        sess.excel = None
        if sess.step in {"pdf_extract", "pdf_compress", "pdf_merge", "case_lookup", "excel"}:
            sess.step = ""
            sess.pdf_document = None
            sess.pdf_merge = None
            sess.case_lookup = None
            sess.case_choices.clear()
        return
    poll_action = ""
    if text == "/polls" and not payload:
        poll_action = text
    elif callback_id and payload.partition(":")[0] in {
        "polls", "poll_list", "poll_new", "poll_view", "poll_publish", "poll_close", "poll_failures",
    }:
        poll_action = payload
    poll_input = sess.poll_draft and not (payload or callback_id or text.startswith("/"))
    administrative_input = sess.step in {"from", "to", "case_lookup"} and not (payload or callback_id or text.startswith("/"))
    administrative_request = action in ADMINISTRATIVE_ACTIONS or action.startswith(("court:", "case_watch:", "case_watches:", "case_unwatch:")) or administrative_input
    administrative_allowed = False
    if administrative_request or action == "/cancel":
        administrative_allowed = can_access_administrative(target, allow_group=action == "/weekly_here")
    if not (poll_action or poll_input or administrative_request or administrative_allowed) and not is_allowed(target):
        sess.poll_draft = None
        request_access(target)
        return
    notice_action = assignment_notices.open_action(payload) if callback_id else ""
    if notice_action:
        action = notice_action
    if callback_id and source_message_id and not sess.menu_message_id and not notice_action:
        remember_menu(target, sess, source_message_id)
    if callback_id and source_message_id and sess.menu_message_id and source_message_id != sess.menu_message_id and not notice_action:
        safe_ack_callback(callback_id)
        return
    if callback_id:
        safe_ack_callback(callback_id)
        acked = True

    inspector_action = action in {"inspector", "inspector_objects", "inspector_checks"} or action.startswith((
        "inspector_page:", "inspector_period:", "inspector_report:",
    ))
    if not inspector_action:
        sess.inspector_request = None

    if administrative_request and not administrative_allowed:
        sess.assignment_request = None
        sess.assignment_pending = ""
        text = "Раздел «Административное производство» доступен сотрудникам с разрешением в личном чате с ботом."
        sess.case_lookup = None
        sess.case_choices.clear()
        if is_allowed(target):
            sess.step = ""
            sess.consultation = None
            sess.pdf_document = None
            sess.pdf_merge = None
            sess.poll_draft = None
            show_menu(target, text, main_buttons(target))
        else:
            send_text(target, text)
        return

    if poll_action or poll_input:
        sess.excel = None
        sess.step = ""
        sess.consultation = None
        sess.pdf_document = None
        sess.pdf_merge = None
        sess.case_lookup = None
        sess.case_choices.clear()
        sess.assignment_request = None
        sess.assignment_pending = ""
        handle_poll_menu(target, sess, poll_action, text)
        return
    sess.poll_draft = None

    if callback_id and (action == "excel_tools" or action.startswith("excel:")):
        sess.consultation = None
        sess.assignment_request = None
        sess.assignment_pending = ""
        sess.pdf_document = None
        sess.pdf_merge = None
        sess.case_lookup = None
        sess.case_choices.clear()
        if EXCEL_TOOLS_ENABLED:
            handle_excel(target, sess, action, "")
        else:
            sess.excel = None
            sess.step = ""
            show_menu(target, "Раздел «Работа с Excel» временно скрыт.", main_buttons(target))
        return
    if sess.step == "excel":
        if not (payload or callback_id or text.startswith("/")):
            handle_excel(target, sess, "", text)
            return
        sess.excel = None
        sess.step = ""

    assignment_action = callback_id and (action in {"assignment_control", "assignments"} or action.startswith("assignments:"))
    if sess.assignment_request and not (payload or callback_id or text.startswith("/")):
        send_text(target, "Дождитесь ответа на предыдущий запрос по поручениям.")
        return
    assignment_input = sess.assignment_pending and not (payload or callback_id or text.startswith("/"))
    if assignment_action or assignment_input:
        if (target.get("chat_id") and not target.get("_private_chat")) or not target.get("user_id"):
            send_text(target, "Поручения доступны в личном чате с ботом.")
            return
        user_id = normalize_user_id(target["user_id"])
        if not is_allowed(target):
            return
        if assignment_action and action == "assignment_control":
            sess.assignment_request = None
            sess.assignment_pending = ""
            sess.step = ""
            sess.consultation = None
            sess.pdf_document = None
            sess.pdf_merge = None
            sess.case_lookup = None
            sess.case_choices.clear()
            show_menu(target, "Контроль исполнения", assignment_control_buttons(user_id))
            return
        if not assignments.configured_token():
            show_menu(target, "База поручений пока не подключена.", assignment_control_buttons(user_id))
            return
        if sess.assignment_request:
            send_text(target, "Предыдущий запрос ещё обрабатывается.")
            return
        pending = sess.assignment_pending
        if assignment_input:
            if isinstance(pending, assignment_creation.Draft):
                action = assignment_creation.INPUT
            elif isinstance(pending, assignment_reports.Draft):
                action = "assignments:input"
            else:
                if not 0 < len(text) <= assignments.COMMENT_LIMIT:
                    send_text(target, f"Отправьте комментарий до {assignments.COMMENT_LIMIT} символов.")
                    return
                action = f"assignments:save:{pending}"
        elif action in {"assignments:input", assignment_creation.INPUT} or action.startswith("assignments:save:"):
            # These transitions accept typed messages only, never callback-provided values.
            return
        choice = AssignmentRequest(action, text if assignment_input else "", pending,
                                   tuple(target.get("_files", [])) if assignment_input else (),
                                   source_message_id if notice_action else "")
        sess.assignment_pending = ""
        sess.assignment_request = choice
        try:
            assignment_queue.put_nowait((target, sess, choice))
        except queue.Full:
            sess.assignment_request = None
            sess.assignment_pending = pending
            send_text(target, "ДИТейбл занят. Попробуйте ещё раз через минуту.")
        else:
            sess.step = ""
            sess.consultation = None
            sess.pdf_document = None
            sess.pdf_merge = None
            sess.case_lookup = None
            sess.case_choices.clear()
        return
    sess.assignment_request = None
    sess.assignment_pending = ""

    if sess.step in {"pdf_extract", "pdf_compress"}:
        if not (payload or callback_id or text.startswith("/")):
            handle_pdf_input(target, sess, text)
            return
        sess.step = ""
        sess.pdf_document = None

    if sess.step == "pdf_merge":
        if action in {"pdf_merge_run", "pdf_compare_run"} or not (payload or callback_id or text.startswith("/")):
            handle_pdf_merge(target, sess, action)
            return
        sess.step = ""
        sess.pdf_merge = None

    if sess.step == "case_lookup":
        if administrative_input:
            queue_case_lookup(target, sess, text)
            return
        sess.step = ""
        sess.case_lookup = None
        if not action.startswith("case_watch:"):
            sess.case_choices.clear()

    if action in {"/start", "start", "Старт", "main"}:
        sess.step = ""
        sess.consultation = None
        if not callback_id and not private_menu_user(target):
            sess.menu_message_id = None
        show_menu(target, "Главное меню", main_buttons(target))
    elif action == "okr_open" and callback_id and can_view_okr(target):
        storage = okr_storage.configured_storage()
        username = okr_data.mini_app_username()
        if storage and username and okr_data.read_snapshot(okr_data.SNAPSHOT):
            try:
                launch = MiniAppLaunch(username, okr_storage.launch_payload(storage))
            except ValueError:
                pass
            else:
                show_menu(target, "ОКР службы. Временная ссылка действует 3 минуты.", [
                    [("📈 Открыть сводку", launch)], [("🔄 Обновить ссылку", "okr_open")], [("🏠 Главное меню", "main")],
                ])
                return
        show_menu(target, "Данные ОКР пока не готовы. Попробуйте позже.", main_buttons(target))
    elif inspector_action:
        handle_inspector(target, sess, action)
    elif action == "administrative":
        if sess.step == "consultant":
            sess.step = ""
        show_menu(target, "Административное производство", administrative_buttons())
    elif action == "case_lookup":
        sess.step = "case_lookup"
        sess.consultation = None
        show_menu(target, "Введите номер дела целиком, например 5-123/2026.", [nav_buttons("administrative")])
    elif action == "case_watches" or action.startswith("case_watches:"):
        page = action.partition(":")[2]
        show_case_watches(target, int(page) if re.fullmatch(r"\d{1,5}", page) else 0)
    elif action.startswith("case_watch:") and callback_id:
        selected = sess.case_choices.get(action.partition(":")[2])
        sess.case_choices.clear()
        if selected:
            added = case_tracking.subscribe(normalize_user_id(target["user_id"]), *selected)
            show_case_watches(target, notice="Подписка включена." if added else "Вы уже следите за этим делом.")
        else:
            show_menu(target, "Найдите дело снова, чтобы подписаться.", administrative_buttons())
    elif action.startswith("case_unwatch:") and callback_id:
        removed = case_tracking.unsubscribe(normalize_user_id(target["user_id"]), action.partition(":")[2])
        show_case_watches(target, notice="Подписка отключена." if removed else "Этой подписки уже нет.")
    elif action.partition(" ")[0] in {"vacation", "/vacation", "/vacation_link", "/vacation_unlink"}:
        handle_vacation(target, sess, action)
    elif action in {"pdf_tools", "pdf_extract", "pdf_merge", "pdf_compress", "pdf_compare"}:
        if target.get("chat_id") and not target.get("_private_chat"):
            send_text(target, "Откройте личный чат с ботом для работы с PDF.")
        elif action == "pdf_tools":
            sess.step = ""
            sess.consultation = None
            show_menu(target, "Работа с PDF", pdf_tool_buttons())
        elif action in {"pdf_merge", "pdf_compare"}:
            sess.step = "pdf_merge"
            sess.consultation = None
            compare = action == "pdf_compare"
            sess.pdf_merge = PdfMerge(normalize_user_id(target["user_id"]), compare=compare)
            if compare:
                instruction = (
                    "Пришлите старый PDF, затем новый. Сравнение работает по тексту. "
                    f"В каждом файле до {pdf_pages.MAX_PAGES} страниц, общий размер до 64 МБ."
                )
            else:
                instruction = "Пришлите от двух до десяти PDF в нужном порядке. Общий размер — до 64 МБ."
            show_menu(target, instruction, [nav_buttons("pdf_tools")])
        else:
            sess.step = action
            sess.consultation = None
            text = "Пришлите один PDF-файл размером до 64 МБ."
            if action == "pdf_compress":
                text += " Бот уменьшит размер изображений внутри PDF."
            show_menu(target, text, [nav_buttons("pdf_tools")])
    elif action in {"/month", "month"}:
        sess.date_from, sess.date_to = last_full_month()
        sess.court = None
        sess.step = "month_court"
        show_menu(target, f"Период: {sess.date_from:%d.%m.%Y}-{sess.date_to:%d.%m.%Y}. Выберите суд.", court_buttons("court"))
    elif action in {"/week", "week"}:
        sess.date_from, sess.date_to = last_full_week()
        sess.court = None
        sess.step = "week_court"
        show_menu(target, f"Период: {sess.date_from:%d.%m.%Y}-{sess.date_to:%d.%m.%Y}. Выберите суд.", court_buttons("court"))
    elif action in {"/period", "period"}:
        sess.step = "period"
        show_menu(target, "Выберите период выгрузки.", period_buttons())
    elif action == "period_current":
        sess.date_from, sess.date_to = current_week()
        sess.court = None
        sess.step = "period_court"
        show_menu(target, f"Период: {sess.date_from:%d.%m.%Y}-{sess.date_to:%d.%m.%Y}. Выберите суд.", court_buttons("court"))
    elif action == "period_custom":
        sess.court = None
        sess.step = "from"
        show_menu(target, "Введите дату начала в формате ДД.ММ.ГГГГ.", [nav_buttons("period")])
    elif action == "status" or action == "/status":
        job = jobs.get(sess.last_job or "")
        buttons = [[("🔄 Обновить статус", "status")], nav_buttons("administrative")]
        if not job:
            show_menu(target, "Задач пока нет.", buttons)
        else:
            if job.status == "done" and weekly_reports.find(OUTPUT_ROOT, job.date_from, job.date_to, job.court, set(COURTS)):
                sess.date_from, sess.date_to, sess.court = job.date_from, job.date_to, job.court
                sess.step = "confirm"
                buttons.insert(0, [WEEK_DOWNLOAD_BUTTON])
            show_menu(target, f"Последняя задача: {job.status}. Суд: {court_name(job.court)}. Записей: {job.rows}. Ошибка: {job.error or '-'}", buttons)
    elif action == "consultant":
        if not gigachat.AUTH_KEY:
            show_menu(target, "Онлайн-консультант пока недоступен.", CONSULTATION_BUTTONS)
        elif target.get("chat_id") and not target.get("_private_chat"):
            show_menu(target, "Откройте личный чат с ботом, чтобы задать вопрос консультанту.", CONSULTATION_BUTTONS)
        else:
            sess.step = "consultant"
            sess.consultation = Consultation()
            show_menu(target, "Напишите вопрос. Бот отправит его в GigaChat.", CONSULTATION_BUTTONS)
    elif action == "/weekly_here":
        if save_weekly_chat(target):
            show_menu(target, "Получатель сохранен для воскресных уведомлений по СГСН.", main_buttons(target))
        else:
            show_menu(target, "Не удалось определить получателя уведомлений.", main_buttons(target))
    elif action in {"cancel", "/cancel"}:
        sess.step = ""
        sess.consultation = None
        buttons = administrative_buttons() if administrative_allowed else main_buttons(target)
        show_menu(target, "Отменено.", buttons)
    elif action == "choose_court":
        sess.step = "period_court"
        show_menu(target, "Выберите суд.", court_buttons("court"))
    elif action.startswith("court:"):
        if not sess.date_from or not sess.date_to:
            sess.step = "period"
            show_menu(target, "Сначала выберите период выгрузки.", period_buttons())
        else:
            court = action.split(":", 1)[1]
            sess.court = None if court == "all" else court
            sess.step = "confirm"
            show_confirm(target, sess)
    elif action in {"run_confirm", "week_download", "week_refresh"}:
        handle_export_request(target, sess, action)
    elif sess.step == "consultant" and sess.consultation is not None:
        if not (payload or callback_id or text.startswith("/")):
            ask_consultant(target, sess.consultation, text)
    elif administrative_input and sess.step == "from":
        parsed = parse_ru_date(text)
        if not parsed:
            show_menu(target, "Не понял дату. Введите в формате ДД.ММ.ГГГГ, например 29.07.2026.", [nav_buttons("period")])
            return
        sess.date_from = parsed
        sess.step = "to"
        show_menu(target, "Введите дату окончания в формате ДД.ММ.ГГГГ.", [nav_buttons("period")])
    elif administrative_input and sess.step == "to":
        parsed = parse_ru_date(text)
        if not parsed:
            show_menu(target, "Не понял дату. Введите в формате ДД.ММ.ГГГГ, например 29.07.2026.", [nav_buttons("period")])
            return
        if sess.date_from and parsed < sess.date_from:
            show_menu(target, "Дата окончания не может быть раньше даты начала.", [nav_buttons("period")])
            return
        sess.date_to = parsed
        sess.step = "period_court"
        show_menu(target, "Выберите суд.", court_buttons("court"))
    else:
        show_menu(target, "Выберите действие.", main_buttons(target))
    if callback_id and not acked:
        safe_ack_callback(callback_id)


def poll() -> None:
    marker = None
    while True:
        params = {"limit": 20, "timeout": 30, "types": "bot_started,message_created,message_callback"}
        if marker is not None:
            params["marker"] = marker
        try:
            data = request("GET", "/updates", params, timeout=params["timeout"] + 5)
        except Exception as exc:
            print(f"poll error: {exc}", file=sys.stderr)
            time.sleep(5)
            continue
        marker = data.get("marker", marker)
        for update in data.get("updates") or []:
            try:
                handle(*extract_event(update))
            except Exception as exc:
                print(f"update error: {exc}", file=sys.stderr)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--poll", action="store_true", help="run MAX long polling bot")
    args = parser.parse_args()
    if not args.poll:
        parser.error("use --poll")
    for _ in range(max(1, WORKER_COUNT)):
        threading.Thread(target=worker, daemon=True).start()
    threading.Thread(target=report_delivery_worker, daemon=True).start()
    if gigachat.AUTH_KEY:
        threading.Thread(target=consultation_worker, daemon=True).start()
    threading.Thread(target=pdf_worker, daemon=True).start()
    if EXCEL_TOOLS_ENABLED:
        threading.Thread(target=excel_worker, daemon=True).start()
    threading.Thread(target=case_lookup_worker, daemon=True).start()
    threading.Thread(target=case_tracking_worker, daemon=True).start()
    for _ in range(2):
        threading.Thread(target=inspector_worker, daemon=True).start()
    if assignments.configured_token():
        threading.Thread(target=assignment_worker, daemon=True).start()
        threading.Thread(target=assignment_registry_worker, daemon=True).start()
        threading.Thread(target=assignment_notice_worker, daemon=True).start()
    threading.Thread(target=poll_worker, daemon=True).start()
    threading.Thread(target=vacation_reminder_worker, daemon=True).start()
    if okr_data.TOKEN_FILE.is_file():
        threading.Thread(target=okr_data.sync_forever, daemon=True).start()
    if okr_storage.configured_storage():
        threading.Thread(
            target=okr_data.publish_viewers_forever, args=(okr_dashboard_viewer_ids,), daemon=True,
        ).start()
    if execution_dashboard.enabled():
        def dashboard_admitted():
            return load_allowed_users() | {normalize_user_id(value) for value in ACCESS_ADMIN_USER_IDS}
        threading.Thread(target=execution_dashboard.publish_forever, args=(dashboard_admitted,), daemon=True).start()
    if ditable.enabled():
        threading.Thread(target=ditable.sync_forever, daemon=True).start()
    elif google_sheets.enabled():
        threading.Thread(target=google_sheets.sync_forever, daemon=True).start()
    poll()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
