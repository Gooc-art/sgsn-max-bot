"""Validate the assignments base and connect it to the BOTSGSN service."""

from __future__ import annotations

import base64
import hmac
import json
import os
import re
import subprocess
import time
import urllib.error
from collections import Counter
from pathlib import Path

from connect_okr_storage import (
    SERVICE, SetupError, install_settings, previous_content, restart_bot, service_environment, write_private,
)

import assignments
import ditable
import employee_registry
import okr_data


TOKEN_NAME = "SGSN_ASSIGNMENTS_DITABLE_API_TOKEN"
PIN_NAME = "SGSN_ASSIGNMENTS_EXPECTED_BASE_UUID"
GROUPS_ENABLED = "SGSN_ASSIGNMENTS_GROUPS_ENABLED"
REPORTER_TARGET = "SGSN_ASSIGNMENTS_REPORTER_TARGET"
ENV_FILE = okr_data.STATE_DIR / "assignments.env"
TRANSFER_KEY = okr_data.STATE_DIR / "assignments-transfer.pem"
TRANSFER_LIFETIME = 900
DROP_IN = Path.home() / ".config" / "systemd" / "user" / f"{SERVICE}.d" / "zz-assignments.conf"
# Load this specific base selection after the older execution dashboard environment.
WORK_BASE_DROP_IN = DROP_IN.with_name("zzzz-sgsn-assignments-base.conf")
FIELDS = {
    assignments.UNITS: {"Название": "text"},
    assignments.EMPLOYEES: {"ФИО": "text", "Управление": "link", assignments.MAX_ID: "text"},
    assignments.TASKS: {
        "Поручение": "text", "Исполнитель": "link", "Состояние": "single-select",
        "Дата постановки": "date", "Срок исполнения": "date", "Ожидаемый результат": "long-text",
        assignments.PROGRESS: "single-select", assignments.COMMENT: "long-text",
    },
    assignments.REPORTS: {
        "Название": "text", "Поручение": "link", "Вид": "single-select",
        "Срок отчёта": "date", "Дата сдачи": "date", "Результат": "long-text",
        "Ссылка РСЭД": "url", "Файлы": "file", "Проверка": "single-select",
        "Проверил": "text", "Дата решения": "date", "Замечание": "long-text",
    },
}
WORKFLOW_COLUMNS = {
    assignments.PROGRESS: {
        "column_type": "single-select",
        "column_data": {"options": [
            {"id": "100001", "name": assignments.ACTIVE, "color": "#D7E8FF", "textColor": "#212529"},
            {"id": "100002", "name": assignments.READY, "color": "#FFEAB6", "textColor": "#212529"},
        ]},
    },
    assignments.COMMENT: {"column_type": "long-text"},
}
GROUP_FIELDS = {
    assignments.TASKS: {assignments.REPORT_MODE: "single-select", assignments.REPORTER: "link"},
    assignments.REPORTS: {"Участник": "link", "Что сдаётся": "single-select"},
    assignments.PARTICIPANTS: {
        "Поручение": "link", "Сотрудник": "link", "Роль": "single-select", "Срок участника": "date",
        assignments.PARTICIPANT_STATUS: "single-select", assignments.PARTICIPANT_COMMENT: "long-text",
        "Что сделать": "long-text",
    },
}
NOTICE_COLUMNS = {
    assignments.PUBLICATION: {
        "column_type": "single-select",
        "column_data": {"options": [
            {"id": "100001", "name": assignments.PUBLISHED, "color": "#DDFFE6", "textColor": "#212529"},
        ]},
    },
    assignments.REVIEWER: {"column_type": "text"},
    assignments.AUTHOR: {"column_type": "text"},
}


def openssl(*args: str, data: bytes = b"") -> bytes:
    result = subprocess.run(["openssl", *args], input=data, capture_output=True, timeout=30)
    if result.returncode:
        raise SetupError("The one-time credential transfer could not be processed.")
    return result.stdout


def prepare_transfer() -> None:
    key = openssl("genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:3072")
    public_key = openssl("pkey", "-pubout", "-outform", "DER", data=key)
    write_private(TRANSFER_KEY, key)
    print(f"::notice::assignments-public-key {base64.b64encode(public_key).decode()}")


def receive_transfer(envelope: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9+/]{512}", envelope):
        raise SetupError("Supply only the encrypted one-time assignments envelope.")
    try:
        if not 0 <= time.time() - TRANSFER_KEY.stat().st_mtime <= TRANSFER_LIFETIME:
            TRANSFER_KEY.unlink(missing_ok=True)
            raise SetupError("The one-time assignments key expired. Generate a new key.")
    except FileNotFoundError:
        raise SetupError("Generate a one-time assignments key on BOTSGSN first.") from None
    decrypted = openssl("pkeyutl", "-decrypt", "-inkey", str(TRANSFER_KEY),
                        "-pkeyopt", "rsa_padding_mode:oaep", "-pkeyopt", "rsa_oaep_md:sha256",
                        data=base64.b64decode(envelope, validate=True))
    TRANSFER_KEY.unlink()
    try:
        return decrypted.decode("ascii")
    except UnicodeDecodeError:
        raise SetupError("The encrypted assignments credential is invalid.") from None


def table_fields(client: ditable.Ditable) -> dict[str, dict[str, str]]:
    return {
        table["name"]: {column["name"]: column["type"] for column in table["columns"]}
        for table in client.base_request("GET", "/metadata/")["metadata"]["tables"]
    }


def group_schema(client: ditable.Ditable, fields: dict[str, dict[str, str]]) -> str:
    if assignments.PARTICIPANTS not in fields:
        return ""
    for table, expected in GROUP_FIELDS.items():
        if not fields.get(table, {}).items() >= expected.items():
            raise SetupError(f"The group columns are incomplete in «{table}».")
    tables = {t["name"]: t for t in client.base_request("GET", "/metadata/")["metadata"]["tables"]}
    def destination(table: str, column: str) -> str:
        match = next(c for c in tables[table]["columns"] if c["name"] == column)
        link = match.get("data") or {}
        if link.get("is_multiple") or link.get("table_id") != tables[table]["_id"]:
            raise SetupError(f"The single-row link «{table} / {column}» needs checking.")
        return link.get("other_table_id", "")
    for table, column, expected in [
        (assignments.PARTICIPANTS, "Поручение", assignments.TASKS),
        (assignments.PARTICIPANTS, "Сотрудник", assignments.EMPLOYEES),
        (assignments.REPORTS, "Участник", assignments.PARTICIPANTS),
        (assignments.REPORTS, "Поручение", assignments.TASKS),
    ]:
        if destination(table, column) != tables[expected]["_id"]:
            raise SetupError(f"The link «{table} / {column}» points to a different table.")
    reporter = destination(assignments.TASKS, assignments.REPORTER)
    if reporter == tables[assignments.EMPLOYEES]["_id"]:
        return "employee"
    if reporter == tables[assignments.PARTICIPANTS]["_id"]:
        return "participant"
    raise SetupError("The common report author link points to a different table.")


def check_base(token: str) -> tuple[ditable.Ditable, set[str], str]:
    client = ditable.Ditable(token)
    access = client.authenticate()
    if access.get("permission") in {"r", "read", "read-only"}:
        raise SetupError("The assignments base API token needs read and write access.")
    tables = table_fields(client)
    missing = []
    for name, columns in FIELDS.items():
        current = tables.get(name)
        if current is None:
            missing.append(f"table «{name}»")
            continue
        for column, kind in columns.items():
            if name == assignments.TASKS and column in WORKFLOW_COLUMNS and column not in current:
                continue
            if current.get(column) != kind:
                missing.append(f"«{name}» / «{column}» ({kind})")
    if missing:
        # Never log identifiers, arbitrary table names or cell values in this public repository.
        if not (tables.keys() & FIELDS.keys()):
            signatures = [{"ФИО", "Управление"}, {"Поручение", "Исполнитель"}, {"Вид", "Проверка"}]
            similar = sum(any(fields <= columns.keys() for columns in tables.values()) for fields in signatures)
            print(f"::notice::The selected base contains {len(tables)} tables. "
                  f"Matching employee, task or report column groups: {similar}/3.")
        raise SetupError("DiTable schema does not match the assignments template. Expected " + ", ".join(missing) + ".")
    staff = client.list_rows(assignments.EMPLOYEES)
    if not staff or not client.list_rows(assignments.UNITS):
        raise SetupError("The assignments base has an empty employee or department directory. Check the import.")
    reporter_target = group_schema(client, tables)
    if reporter_target:
        client.list_rows(assignments.PARTICIPANTS)
        print("::notice::The group assignments schema is accessible.")
    columns = tables[assignments.TASKS]
    for column, settings in WORKFLOW_COLUMNS.items():
        if column not in columns:
            client.base_request("POST", "/columns/", {
                "table_name": assignments.TASKS, "column_name": column, **settings,
            })
    if any(column not in columns for column in WORKFLOW_COLUMNS):
        if not table_fields(client)[assignments.TASKS].items() >= FIELDS[assignments.TASKS].items():
            raise SetupError("DiTable did not confirm the workflow columns.")
        print("::notice::Added the missing workflow columns to the confirmed assignments base.")
    print(f"::notice::The employee table contains {len(staff)} rows.")
    print("::notice::The expected DiTable assignments schema and the employee table are accessible.")
    return client, {row["_id"] for row in staff if assignments.text(row, assignments.MAX_ID)}, reporter_target


def verify_staff_readback(client: ditable.Ditable, already_linked: set[str]) -> None:
    for attempt in range(6):
        rows = client.list_rows(assignments.EMPLOYEES)
        linked = {row["_id"] for row in rows if assignments.text(row, assignments.MAX_ID)}
        added = len(linked - already_linked)
        if added or attempt == 5:
            print(f"::notice::DiTable read-back found {len(linked)} linked employees, with {added} newly linked during setup.")
            return
        time.sleep(2)


def active_token_matches(token: str, reporter_target: str) -> bool:
    env = service_environment()
    return (hmac.compare_digest(env.get(TOKEN_NAME, "").encode(), token.encode())
            and env.get(GROUPS_ENABLED, "0") == str(int(bool(reporter_target)))
            and env.get(REPORTER_TARGET, "") == reporter_target)


def probe(token: str) -> None:
    client = ditable.Ditable(token)
    access = client.authenticate()
    tables = table_fields(client)
    names = [*FIELDS, "Участники поручений"]
    missing = [name for name in names if name not in tables]
    if missing:
        raise SetupError("The token does not see these assignments tables: " + ", ".join(missing) + ".")
    for name in names:
        count = len(client.list_rows(name))
        print(f"::notice::{name}: {count} rows")
    print(f"::notice::Read-only token: {access.get('permission') in {'r', 'read', 'read-only'}}.")
    for table, field in ((assignments.TASKS, "Кто сдаёт общий отчёт"),
                         (assignments.REPORTS, "Участник"), (assignments.REPORTS, "Что сдаётся")):
        print(f"::notice::{table} / {field}: {'present' if field in tables[table] else 'missing'}.")


def check_group_links(client: ditable.Ditable) -> None:
    staff = {row["_id"]: assignments.text(row, assignments.MAX_ID)
             for row in client.list_rows(assignments.EMPLOYEES)}
    frequency = Counter(staff.values())
    tasks = {row["_id"]: row for row in client.list_rows(assignments.TASKS)}
    counts = Counter()
    eligible = set()
    for row in client.list_rows(assignments.PARTICIPANTS):
        task = tasks.get(assignments.one_link(row.get("Поручение")))
        person = assignments.one_link(row.get("Сотрудник"))
        user_id = staff.get(person, "")
        counts["rows"] += 1
        if not task:
            counts["task_link"] += 1
        if person not in staff:
            counts["worker_link"] += 1
        elif not re.fullmatch(r"[1-9][0-9]{0,18}", user_id) or frequency[user_id] != 1:
            counts["max_id"] += 1
        if assignments.text(row, "Роль") not in assignments.ROLES:
            counts["role"] += 1
        if task:
            if not assignments.text(task, "Поручение"):
                counts["title"] += 1
            if assignments.text(task, "Состояние") != assignments.ACTIVE:
                counts["inactive"] += 1
            if assignments.text(task, assignments.REPORT_MODE) not in {assignments.INDIVIDUAL, assignments.SHARED}:
                counts["mode"] += 1
            if (user_id and frequency[user_id] == 1 and assignments.text(task, "Поручение")
                    and assignments.text(task, "Состояние") == assignments.ACTIVE
                    and assignments.text(row, "Роль") in assignments.ROLES):
                eligible.add(user_id)
    print(f"::notice::Active tasks have {len(eligible)} participants with a unique linked MAX ID.")
    if not eligible and counts["rows"]:
        print("::notice::Participant diagnostics. " + ", ".join(
            f"{label} = {counts[key]}" for key, label in [
                ("task_link", "missing assignment"), ("worker_link", "missing employee"),
                ("max_id", "missing or duplicate MAX ID"), ("role", "missing role"),
                ("title", "missing title"), ("inactive", "assignment not in progress"),
                ("mode", "report mode missing"),
            ]
        ) + ".")


def check_card_delivery(client: ditable.Ditable, env: dict[str, str]) -> None:
    """Summarize published cards and notification outcomes without logging personnel."""
    import assignment_notices
    import assignment_roster

    a = assignments
    for name in (GROUPS_ENABLED, REPORTER_TARGET, "SGSN_ASSIGNMENTS_MANAGER_IDS",
                 "SGSN_ASSIGNMENTS_SERVICE_MANAGER_IDS"):
        os.environ[name] = env.get(name, "")
    fields = assignment_roster._fields(client)[a.TASKS]
    staff = {row["_id"]: row for row in client.list_rows(a.EMPLOYEES)}
    units = {row["_id"]: a.text(row, "Название") for row in client.list_rows(a.UNITS)}
    max_ids = {}
    for employee_id, row in staff.items():
        max_ids.setdefault(a.text(row, a.MAX_ID), []).append(employee_id)
    tasks = {task.id: task for task in a.load_tasks(client, staff, units)}
    counts = Counter()
    for row in client.list_rows(a.TASKS):
        if a.text(row, a.PUBLICATION) != a.PUBLISHED:
            continue
        counts["published"] += 1
        _, people, invalid = a.direct_roster(row)
        counts["selected"] += len(people)
        counts["role_conflict"] += invalid
        counts["unknown_employee"] += len(set(people) - staff.keys())
        if people:
            fresh = assignment_roster._get_task(client, row["_id"], fields)
            counts["inconsistent_roster_read"] += a.direct_roster(fresh) != a.direct_roster(row)
        task = tasks.get(row["_id"])
        counts["linked"] += len(task.participants) if task else 0
        counts["not_active"] += a.text(row, "Состояние") != a.ACTIVE
        counts["reviewer_invalid"] += a.resolve_reviewer(row, staff, max_ids, set(people))[1]
        counts["reviewer_assigned_as_worker"] += a.one_link(row.get(a.REVIEWER_LINK)) in people
        counts["ready"] += bool(task and task.state == a.ACTIVE and not a.publication_error(task))
    logs = subprocess.run(
        ["journalctl", "--user", "-u", SERVICE, "--since", "4 minutes ago", "--no-pager", "-o", "cat"],
        text=True, capture_output=True, check=False,
    )
    roster_errors = {
        line for line in logs.stdout.splitlines()
        if re.fullmatch(r"Assignments roster blocked: [A-Za-z]+(?: HTTP [0-9]{3})? [a-z_0-9:/]*", line)
    }
    for line in sorted(roster_errors):
        print(f"::notice::{line}")
    history = Counter(state for _, _, _, state in assignment_notices.recorded(client.base_uuid, "assignment:"))
    print("::notice::Published-card diagnostics: " + ", ".join(f"{key}={counts[key]}" for key in (
        "published", "selected", "linked", "role_conflict", "unknown_employee",
        "inconsistent_roster_read", "not_active", "reviewer_invalid", "reviewer_assigned_as_worker", "ready",
    )) + ".")
    print("::notice::MAX assignment delivery: " + ", ".join(f"{key}={history[key]}" for key in (
        "sent", "failed", "blocked", "unknown", "pending", "sending",
    )) + ".")


def check_running() -> None:
    env = service_environment()
    token = env.get(TOKEN_NAME, "").strip()
    if not token:
        print("::notice::The running bot has no assignments base configured.")
        return
    print("::notice::The running bot has an assignments credential.")
    configured = any(env.get(key, "").strip() for key in (
        "SGSN_ASSIGNMENTS_MANAGER_IDS", "SGSN_ASSIGNMENTS_SERVICE_MANAGER_IDS",
    ))
    print(f"::notice::Assignment manager configuration present: {configured}.")
    client = ditable.Ditable(token)
    tables = table_fields(client)
    if any(not tables.get(name, {}).items() >= expected.items() for name, expected in FIELDS.items()):
        raise SetupError("The running bot's assignments base needs a schema check.")
    reporter_target = group_schema(client, tables)
    if not active_token_matches(token, reporter_target):
        raise SetupError("The running bot's group settings do not match the assignments base.")
    names = [*FIELDS, assignments.PARTICIPANTS] if reporter_target else list(FIELDS)
    for name in names:
        client.list_rows(name)
    print(f"::notice::The running bot can read all {len(names)} assignments tables.")
    if reporter_target:
        check_group_links(client)
        if assignments.TASK_NUMBER in tables[assignments.TASKS]:
            check_card_delivery(client, env)


def enable_notices() -> None:
    env = service_environment()
    token = env.get(TOKEN_NAME, "").strip()
    if not token:
        raise SetupError("Connect the assignments base before enabling publication.")
    client = ditable.Ditable(token)
    fields = table_fields(client)
    reporter_target = group_schema(client, fields)
    if not reporter_target or not active_token_matches(token, reporter_target):
        raise SetupError("The live assignment group connection is required.")
    if any(not fields.get(name, {}).items() >= expected.items() for name, expected in FIELDS.items()):
        raise SetupError("The live assignment schema does not match the template.")
    for column, spec in NOTICE_COLUMNS.items():
        existing = fields[assignments.TASKS].get(column)
        if existing and existing != spec["column_type"]:
            raise SetupError(f"The column «{column}» has a different type.")
        if not existing:
            client.base_request("POST", "/columns/", {
                "table_name": assignments.TASKS, "column_name": column, **spec,
            })
    tables = client.base_request("GET", "/metadata/")["metadata"]["tables"]
    tasks = next(table for table in tables if table["name"] == assignments.TASKS)
    by_name = {column["name"]: column for column in tasks["columns"]}
    if (any(by_name.get(name, {}).get("type") != spec["column_type"] for name, spec in NOTICE_COLUMNS.items())
            or not any(option["name"] == assignments.PUBLISHED
                       for option in (by_name[assignments.PUBLICATION].get("data") or {}).get("options", []))):
        raise SetupError("DiTable did not confirm the publication fields and option.")
    print("::notice::The running bot's DiTable has the publication fields and the opt-in publication option.")
    with employee_registry.database() as db:
        ready = db.execute("SELECT 1 FROM sqlite_master WHERE name='assignment_notices' AND type='table'").fetchone()
    if ready:
        print("::notice::The live notification database is initialized.")


def configure_form() -> None:
    import assignments_form_cleanup
    import assignments_form_schema

    env = service_environment()
    token = env.get(TOKEN_NAME, "").strip()
    if not token:
        raise SetupError("Connect the assignments base before configuring its work view.")
    client = ditable.Ditable(token)
    client.authenticate()
    fields = table_fields(client)
    reporter_target = group_schema(client, fields)
    pinned = env.get("SGSN_ASSIGNMENTS_EXPECTED_BASE_UUID", "").strip()
    if (pinned and client.base_uuid != pinned or not reporter_target
            or not active_token_matches(token, reporter_target)):
        raise SetupError("The live assignment group connection is required.")
    if any(not fields.get(name, {}).items() >= expected.items() for name, expected in FIELDS.items()):
        raise SetupError("The live assignment schema does not match the template.")

    fingerprints = os.environ.get("SGSN_ASSIGNMENTS_TITLE_FINGERPRINTS", "").split()
    if len(fingerprints) > 2 or any(not re.fullmatch(r"[a-f0-9]{64}", fingerprint) for fingerprint in fingerprints):
        raise SetupError("Use up to two exact SHA-256 title fingerprints.")
    assignments_form_schema.ensure_schema(client)
    print("::notice::DiTable confirmed three direct staff links and both synchronization fields.")
    if fingerprints:
        recovered = assignments_form_cleanup.recover_titles(client, allowed_fingerprints=fingerprints, apply=True)
        print(f"::notice::Verified restored titles: {len(recovered)}.")
    rows = client.list_rows(assignments.TASKS)
    direct = sum(assignments.direct_roster(row)[0] for row in rows)
    missing_titles = sum(not assignments.text(row, "Поручение") for row in rows)
    print(f"::notice::Verified assignment rows: {len(rows)}. Direct rosters: {direct}. "
          f"Empty task titles: {missing_titles}.")
    try:
        assignments_form_schema.ensure_work_view(client)
    except urllib.error.HTTPError as error:
        print(f"::warning::Work view request returned HTTP {error.code}; the verified staff fields remain available.")
    except (ValueError, RuntimeError) as error:
        print(f"::warning::Work view could not be verified ({type(error).__name__}); the verified staff fields remain available.")
    else:
        print("::notice::The DiTable work view was verified through the API.")
    try:
        assignments_form_schema.arrange_work_columns(client)
    except urllib.error.HTTPError as error:
        print(f"::warning::Column order request returned HTTP {error.code}; the work view remains available.")
    except (ValueError, RuntimeError) as error:
        print(f"::warning::Column order could not be verified ({type(error).__name__}); the work view remains available.")
    else:
        print("::notice::Staff, deadline, result and publication fields were verified directly after the task name.")


def connect(token: str, *, checked=None, pin: str = "") -> None:
    client, already_linked, reporter_target = checked or check_base(token)

    def loaded_settings() -> tuple[bool, bool, bool]:
        live = service_environment()
        return (hmac.compare_digest(live.get(TOKEN_NAME, "").encode(), token.encode()),
                live.get(GROUPS_ENABLED) == str(int(bool(reporter_target)))
                and live.get(REPORTER_TARGET, "") == reporter_target,
                not pin or live.get(PIN_NAME) == pin)

    def connected() -> bool:
        return all(loaded_settings())

    if connected():
        print("::notice::The running BOTSGSN service already has the assignments base token.")
        verify_staff_readback(client, already_linked)
        return
    files = (
        (ENV_FILE, (f"{TOKEN_NAME}={token}\n{GROUPS_ENABLED}={int(bool(reporter_target))}\n"
                    f"{REPORTER_TARGET}={reporter_target}\n"
                    + (f"{PIN_NAME}={pin}\n" if pin else "")).encode(), "assignments environment file"),
        (WORK_BASE_DROP_IN if pin else DROP_IN,
         b"[Service]\nEnvironmentFile=%h/.config/sgsn-max-bot/assignments.env\n", "assignments systemd drop-in"),
    )
    previous = {path: previous_content(path, label) for path, _, label in files}
    installed = []
    try:
        for path, content, label in files:
            install_settings(path, content, label)
            installed.append(path)
        restart_bot()
        for _ in range(5):
            try:
                if connected():
                    print("::notice::The running BOTSGSN service loaded the DiTable assignments token.")
                    break
            except (OSError, SetupError):
                pass
            time.sleep(1)
        else:
            token_ok, groups_ok, pin_ok = loaded_settings()
            print(f"::warning::Loaded assignment settings. Token: {token_ok}; "
                  f"group format: {groups_ok}; base binding: {pin_ok}.")
            raise SetupError("The running BOTSGSN service did not load the new assignments settings.")
    except Exception:
        for path in reversed(installed):
            try:
                if previous[path] is None:
                    path.unlink(missing_ok=True)
                else:
                    write_private(path, previous[path])
            except OSError:
                print("::error::Failed to restore one of the previous assignments settings.")
        if len(installed) == len(files):
            try:
                restart_bot()
            except subprocess.CalledProcessError:
                print("::error::Failed to restart the bot after restoring its previous assignments settings.")
        raise
    verify_staff_readback(client, already_linked)


def check_assignment_dashboard() -> None:
    from connect_okr_storage import APP_URL, ORIGIN, get, signed_snapshot
    from deploy_okr_menu import FUNCTION_URL, OPENER
    from execution_dashboard import BOARD, POLICY_LIMIT, VIEWERS, eligible
    import max_bot
    import okr_storage
    import urllib.parse
    import urllib.request

    env = service_environment()
    status, _, page = get(APP_URL, limit=900000)
    if status != 200 or b"execution_access" not in page:
        raise SetupError("The live MAX mini-app does not expose the execution tab.")
    if env.get("SGSN_ASSIGNMENTS_EXECUTION_ENABLED") != "1":
        raise SetupError("The running bot is not publishing the execution dashboard.")
    storage = okr_storage.Storage(
        env["SGSN_OKR_S3_BUCKET"], env["SGSN_OKR_S3_ACCESS_KEY"], env["SGSN_OKR_S3_SECRET_KEY"], VIEWERS,
    )
    if storage.bucket != assignments.PRIVATE_BUCKET:
        raise SetupError("The execution dashboard must use the private bucket.")
    status, _, raw = signed_snapshot(storage)
    if status != 200 or len(raw) > POLICY_LIMIT:
        raise SetupError(f"Execution dashboard policy returned HTTP {status}.")
    policy = json.loads(raw)
    bot_admin_ids = env.get("SGSN_ACCESS_ADMIN_USER_IDS", env.get("SUD_ADMIN_USER_IDS", "23325864"))
    admitted = eligible(max_bot.load_allowed_users() | {value.strip() for value in bot_admin_ids.split(",")})
    if policy.get("max_user_ids") != admitted or not admitted:
        raise SetupError("The published execution dashboard audience differs from the bot access list.")
    if type(policy.get("updated_at")) is not int or not -15 <= time.time() - policy["updated_at"] <= 150:
        raise SetupError("The dashboard access list is stale.")
    if get(f"https://storage.yandexcloud.net/{storage.bucket}/{BOARD}")[0] not in {403, 404}:
        raise SetupError("The execution board is accessible without private storage credentials.")
    bot_token = env.get("MAX_TOKEN", "")
    if not bot_token:
        raise SetupError("The running bot credential is missing.")
    key = hmac.digest(b"WebAppData", bot_token.encode(), "sha256")

    def request_view(view: str, user_id: str) -> tuple[int, bytes]:
        fields = {"auth_date": str(int(time.time())), "user": json.dumps({"id": int(user_id)})}
        canonical = "\n".join(f"{name}={value}" for name, value in sorted(fields.items()))
        fields["hash"] = hmac.digest(key, canonical.encode(), "sha256").hex()
        request = urllib.request.Request(
            f"{FUNCTION_URL}?view={view}", data=urllib.parse.urlencode(fields).encode(),
            headers={"Origin": ORIGIN, "Content-Type": "text/plain;charset=UTF-8"},
        )
        try:
            with OPENER.open(request, timeout=12) as response:
                return response.status, response.read(okr_data.MAX_SNAPSHOT_BYTES + 1)
        except urllib.error.HTTPError as error:
            return error.code, b""

    old = okr_data.allowed_viewers(env.get("SGSN_ASSIGNMENTS_EXECUTION_VIEWER_IDS", ""))
    viewer = next((uid for uid in admitted if uid not in old), admitted[0])
    access, _ = request_view("execution_access", viewer)
    board_status, raw = request_view("execution", viewer)
    denied, _ = request_view("execution_access", "9223372036854775807")
    if (access, board_status, denied) != (200, 200, 403):
        raise SetupError(f"Live execution endpoint check returned HTTP {access}/{board_status}/{denied}.")
    board = json.loads(raw)
    if board.get("type") != "execution" or not isinstance(board.get("tasks"), list):
        raise SetupError("Unexpected response from the execution dashboard.")
    units = board.get("units", [])
    sector_units = [unit for unit in units if isinstance(unit, str) and "цифровизац" in unit.casefold()]
    sector_tasks = [
        task for task in board["tasks"]
        if any(isinstance(unit, str) and "цифровизац" in unit.casefold()
               for unit in [task.get("unit"), *(person.get("unit") for person in task.get("participants", []))])
    ]
    script = re.search(rb'<script id="execution-js">([\s\S]*?)</script>', page)
    ui = script.group(1).decode("utf-8") if script else ""
    print(f"::notice::Execution directory: {len(units)} divisions, "
          f"{len(sector_units)} digitization entries, {len(sector_tasks)} digitization assignments; "
          f"{sum(task.get('state') == assignments.ACTIVE for task in sector_tasks)} active.")
    if ui:
        parts = ui.splitlines()
        for marker, before, after in (
            ("const memberships", 0, 7), ("const comparable", 0, 20),
            ('get("areas").replaceChildren(...unitButtons)', 10, 4), ("const areas=", 0, 5),
        ):
            index = next((idx for idx, line in enumerate(parts) if marker in line), None)
            if index is not None:
                snippet = " | ".join(line.strip() for line in parts[max(0, index-before):index+after])
                print("::notice::Public execution UI: " + snippet[:2500])
    today = board["today"]
    print(f"::notice::Digitization active and overdue: "
          f"{sum(task.get('state') == assignments.ACTIVE and bool(task.get('due')) and task['due'] < today for task in sector_tasks)}.")
    print(f"::notice::Execution dashboard access equals bot access for {len(admitted)} users. "
          f"Full dashboard verified with {len(board['tasks'])} visible assignments, "
          "and MAX access outside the bot was denied.")


def approve_assigned_reviewers() -> None:
    a = assignments
    env = service_environment()
    allowed = set(os.environ.get("SGSN_ASSIGNMENTS_REVIEWER_FINGERPRINTS", "").split())
    if not 1 <= len(allowed) <= 12 or any(not re.fullmatch(r"[a-f0-9]{64}", item) for item in allowed):
        raise SetupError("Provide the approved reviewer identity fingerprints.")
    client = ditable.Ditable(env.get(TOKEN_NAME, ""))
    client.authenticate()
    if client.base_uuid != env.get(PIN_NAME) or env.get(GROUPS_ENABLED) != "1":
        raise SetupError("Reviewers require the verified group assignments base.")
    staff = client.list_rows(a.EMPLOYEES)
    matches = Counter(a.reviewer_fingerprint(a.text(row, "ФИО")) for row in staff)
    if any(matches[item] != 1 for item in allowed):
        raise SetupError(f"Only {sum(matches[item] == 1 for item in allowed)} of {len(allowed)} "
                         "approved reviewers match one employee. Check the directory spelling.")
    existing = previous_content(a.ASSIGNED_REVIEWERS, "assigned reviewer policy")
    saved = json.loads(existing) if existing else []
    if not isinstance(saved, list) or any(not isinstance(item, str) or not re.fullmatch(r"[a-f0-9]{64}", item)
                                          for item in saved):
        raise SetupError("The previous reviewer configuration could not be verified.")
    write_private(a.ASSIGNED_REVIEWERS, json.dumps(sorted(set(saved) | allowed)).encode())
    registered = sum(a.is_assigned_reviewer(a.text(row, a.MAX_ID), a.text(row, "ФИО"))
                     for row in staff if a.reviewer_fingerprint(a.text(row, "ФИО")) in allowed)
    print(f"::notice::Authorized {len(allowed)} reviewers only for assignments naming them. "
          f"Confirmed linked MAX profiles: {registered}.")


def switch_work_base(token: str) -> None:
    """Check both bases before attaching the new, imported assignment card."""
    import assignment_details
    import assignments_form_schema

    a = assignments
    env = service_environment()
    old_secret = env.get(TOKEN_NAME, "").strip()
    if not old_secret:
        raise SetupError("The live assignment base could not be identified.")
    target = ditable.Ditable(token)
    target.authenticate()
    print("::notice::The new base token authenticated.")
    fields = table_fields(target)
    extra = {name: dict(columns) for name, columns in assignment_details.FIELDS.items()}
    extra[a.TASKS].update({a.FULL_TEXT: "long-text", "Срок промежуточного отчёта": "date",
                          a.AUTHOR_LINK: "link", a.REVIEWER_LINK: "link", a.PUBLICATION: "single-select"})
    if any(not cols.items() <= fields.get(name, {}).items() for name, cols in extra.items()):
        raise SetupError("The supplied token does not match the new assignment template.")
    tables, missing = assignments_form_schema._read_schema(target)
    if missing or group_schema(target, fields) != "employee":
        raise SetupError("DiTable did not confirm the links from the new assignment template.")
    for name in (a.AUTHOR_LINK, a.REVIEWER_LINK):
        assignments_form_schema._require_link(tables[a.TASKS], name, (tables[a.EMPLOYEES]["_id"],), multiple=False)
    publication = assignments_form_schema._require_column(tables[a.TASKS], a.PUBLICATION, "single-select")
    if a.PUBLISHED not in {opt["name"] for opt in publication["data"]["options"]}:
        raise SetupError("The new base is missing the explicit publication option.")

    print("::notice::The new assignment schema and staff links were confirmed.")
    old = ditable.Ditable(old_secret)
    try:
        old.authenticate()
    except urllib.error.HTTPError as error:
        if error.code not in {401, 403, 404}:
            raise
        # A retired base or revoked token already makes its assignments
        # inaccessible in MAX. The explicit switch can restore service.
        print(f"::warning::The previous DiTable token is no longer usable (HTTP {error.code}).")
    if old.access_token and old.base_uuid != target.base_uuid:
        tasks = [row for row in old.list_rows(a.TASKS) if a.text(row, "Поручение")]
        open_published = [row for row in tasks if a.text(row, a.PUBLICATION) == a.PUBLISHED
                          and a.text(row, "Состояние") not in {a.CLOSED, a.CANCELLED}]
        reports = old.list_rows(a.REPORTS)
        print(f"::notice::Previous base: {len(tasks)} assignments, {len(open_published)} published and open, "
              f"{len(reports)} reports.")
        if open_published or reports:
            raise SetupError("Switch paused. Previous published assignments or reports would disappear from MAX.")

    checked = check_base(token)
    task_rows = target.list_rows(a.TASKS)
    published = sum(a.text(row, a.PUBLICATION) == a.PUBLISHED for row in task_rows)
    print(f"::notice::New template verified. Assignment rows: {len(task_rows)}; marked for publication: {published}.")
    for key in ("SGSN_ASSIGNMENTS_MANAGER_IDS", "SGSN_ASSIGNMENTS_SERVICE_MANAGER_IDS"):
        os.environ[key] = env.get(key, "")
    filled = assignment_details.refresh(target)
    print(f"::notice::Verified automatic fields: {filled['tasks_updated']} assignments and "
          f"{filled['participants_updated']} participant records updated.")
    connect(token, checked=checked, pin=target.base_uuid)
    check_running()


if __name__ == "__main__":
    try:
        if os.environ.get("SGSN_ASSIGNMENTS_ACTION") == "assignments_key":
            prepare_transfer()
        elif os.environ.get("SGSN_ASSIGNMENTS_ACTION") == "assignments_check":
            check_running()
        elif os.environ.get("SGSN_ASSIGNMENTS_ACTION") == "assignments_notices":
            enable_notices()
        elif os.environ.get("SGSN_ASSIGNMENTS_ACTION") == "assignments_form":
            configure_form()
        elif os.environ.get("SGSN_ASSIGNMENTS_ACTION") == "assignments_dashboard_check":
            check_assignment_dashboard()
        elif os.environ.get("SGSN_ASSIGNMENTS_ACTION") == "assignments_reviewers":
            approve_assigned_reviewers()
        else:
            token = os.environ.pop(TOKEN_NAME, "").strip()
            envelope = os.environ.pop("SGSN_ASSIGNMENTS_ENVELOPE", "")
            if envelope:
                token = receive_transfer(envelope)
            if not re.fullmatch(r"[A-Za-z0-9._+/=-]+", token):
                raise SetupError(f"Set {TOKEN_NAME} in GitHub Actions Secrets or use the one-time transfer.")
            if os.environ.get("SGSN_ASSIGNMENTS_ACTION") == "assignments_probe":
                probe(token)
            elif os.environ.get("SGSN_ASSIGNMENTS_ACTION") == "assignments_switch":
                switch_work_base(token)
            else:
                connect(token)
    except SetupError as error:
        print(f"::error::{error}")
        raise SystemExit(1) from None
    except urllib.error.HTTPError as error:
        import traceback

        frame = next((frame for frame in reversed(traceback.extract_tb(error.__traceback__))
                      if frame.filename.endswith("connect_assignments.py") and frame.name != "<module>"), None)
        stage = f" ({frame.name}, line {frame.lineno})" if frame else ""
        print(f"::error::DiTable returned HTTP {error.code} while connecting the assignments base{stage}.")
        raise SystemExit(1) from None
    except Exception as error:
        print(f"::error::Assignments setup failed ({type(error).__name__}).")
        raise SystemExit(1) from None
