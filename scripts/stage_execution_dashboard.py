"""Owner-only deployment helper; no identifiers or credentials go into runner logs."""
from __future__ import annotations

import os
from pathlib import Path
import re
import sqlite3
from contextlib import closing
import sys
import uuid

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

import assignments
import ditable
import employee_registry
import execution_dashboard
from connect_assignments import FIELDS, group_schema, table_fields
from connect_okr_storage import SetupError, install_settings, previous_content, service_environment, SERVICE


REPO=Path(__file__).resolve().parents[1]
ROOTS=("Первое территориальное управление","Второе территориальное управление",
       "Третье территориальное управление","Четвёртое территориальное управление")


def source_owner():
    # The historical default was checked against exactly one independently confirmed project row.
    source=(REPO/"max_bot.py").read_text()
    matched=re.findall(r'os\.environ\.get\("SUD_ADMIN_USER_IDS",\s*"([1-9][0-9]{0,18})"\)',source)
    if len(matched)!=1:
        raise SetupError("Existing owner mapping is not uniquely defined.")
    return matched[0]


def check():
    live=service_environment()
    ids={"MAX_TOKEN","SGSN_ACCESS_ADMIN_USER_IDS","SUD_ADMIN_USER_IDS","SGSN_ALLOWED_USERS_FILE",
         "SGSN_ASSIGNMENTS_DITABLE_API_TOKEN","SGSN_ASSIGNMENTS_GROUPS_ENABLED","SGSN_ASSIGNMENTS_REPORTER_TARGET",
         "SGSN_OKR_S3_BUCKET","SGSN_OKR_S3_ACCESS_KEY","SGSN_OKR_S3_SECRET_KEY"}
    for key in ids:
        if key in live:
            os.environ[key]=live[key]
    del live
    import max_bot as bot
    target=source_owner()
    admitted=lambda: bot.load_allowed_users() | {bot.normalize_user_id(item) for item in bot.ACCESS_ADMIN_USER_IDS}
    if target not in admitted():
        raise SetupError("The historically configured owner does not have active bot admission.")
    token=assignments.configured_token()
    if not token or not assignments.groups_enabled():
        raise SetupError("The live grouped assignments base is not configured.")
    client=ditable.Ditable(token)
    client.authenticate()
    pinned=str(uuid.UUID(client.base_uuid))
    if pinned!=client.base_uuid:
        raise SetupError("Live base identifier is invalid.")
    fields=table_fields(client)
    if any(not fields.get(name,{}).items()>=shape.items() for name,shape in FIELDS.items()):
        raise SetupError("Four required tables do not match the live grouped project schema.")
    target_type=group_schema(client,fields)
    if target_type!="employee" or os.environ.get("SGSN_ASSIGNMENTS_REPORTER_TARGET")!=target_type:
        raise SetupError("The active reporter link is not the employee-directory version of the base.")
    staff=client.list_rows(assignments.EMPLOYEES)
    owners=[r for r in staff if assignments.text(r,assignments.MAX_ID)==target]
    if len(owners)!=1 or not employee_registry.name_key(assignments.text(owners[0],"ФИО")):
        raise SetupError("The owner does not map to exactly one staff row.")
    name_key=employee_registry.name_key(assignments.text(owners[0],"ФИО"))
    db=Path(employee_registry.DATABASE).expanduser().resolve()
    if not db.is_file():
        raise SetupError("The independently managed employee registry was not found.")
    with closing(sqlite3.connect(db.as_uri()+"?mode=ro",uri=True)) as conn:
        registered=[value for value, in conn.execute("SELECT full_name FROM registrations WHERE user_id = ?",(target,))]
        same_names=[uid for uid,value in conn.execute("SELECT user_id, full_name FROM registrations") if employee_registry.name_key(value)==name_key]
        roster=employee_registry.roster_matches(conn,name_key)
    if len(registered)!=1 or employee_registry.name_key(registered[0])!=name_key or same_names!=[target] or len(roster)!=1:
        raise SetupError("The owner must match the independent bot roster and exactly one MAX registration.")
    roots={assignments.text(row,"Название").split(" / ",1)[0].strip() for row in client.list_rows(assignments.UNITS)}
    if not set(ROOTS).issubset(roots):
        raise SetupError("The four approved territorial units do not match.")
    print("Owner-only admission and grouped base verified.")
    return {"SGSN_ASSIGNMENTS_EXECUTION_ENABLED":"1","SGSN_ASSIGNMENTS_EXPECTED_BASE_UUID":pinned,
            "SGSN_ASSIGNMENTS_EXECUTION_VIEWER_IDS":target,"SGSN_ASSIGNMENTS_EXECUTION_TU_NAMES":"|".join(ROOTS)},admitted


def install(config,admitted):
    # Prove both private paths writable before provisioning the worker. No frontend or current bot restarts here.
    os.environ.update(config)
    execution_dashboard.publish_once(admitted)
    print("Protected dashboard snapshot and access policy updated.")
    state=Path.home()/".config"/"sgsn-max-bot"/"execution-dashboard.env"
    drop=Path.home()/".config"/"systemd"/"user"/f"{SERVICE}.d"/"zz-execution-dashboard.conf"
    paths=[(state,"".join(f"{key}={value}\n" for key,value in config.items()).encode()),
           (drop,b"[Service]\nEnvironmentFile=%h/.config/sgsn-max-bot/execution-dashboard.env\n")]
    before={path:previous_content(path,"execution dashboard settings") for path,_ in paths}
    touched=[]
    try:
        for path,body in paths:
            install_settings(path,body,"execution dashboard settings")
            touched.append(path)
    except Exception:
        for path in reversed(touched):
            if before[path] is None:
                path.unlink(missing_ok=True)
            else:
                install_settings(path,before[path],"execution dashboard settings")
        raise
    print("Separate read-only viewer settings staged, awaiting bot deployment.")


if __name__=="__main__":
    try:
        if len(sys.argv)!=2 or sys.argv[1] not in {"check","install"}:
            raise SetupError("Expected read-only check or explicit install.")
        saved,matcher=check()
        if sys.argv[1]=="install":
            install(saved,matcher)
    except SetupError as error:
        print(f"Execution dashboard preflight: {error}",file=sys.stderr)
        raise SystemExit(1)
    except Exception as error:
        print(f"Execution dashboard preflight failed: {type(error).__name__}",file=sys.stderr)
        raise SystemExit(1)
