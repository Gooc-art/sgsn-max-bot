"""Authenticated read-only endpoint for the MAX OKR mini-app."""
from __future__ import annotations

import base64
from datetime import date, datetime
import binascii
import json
import os
import re
import time
import urllib.request

from okr_data import MAX_SNAPSHOT_BYTES, NoRedirect, allowed_viewers
from okr_web import MAX_INIT_DATA_BYTES, max_user_id, snapshot_updated

ORIGIN = "https://sgsnsudservice.storage.yandexcloud.net"
BUCKET_URL = "https://storage.yandexcloud.net/sgsnsudservice-data/"
VIEWERS_OBJECT = "okr-viewers.json"
VIEWERS_MAX_AGE = 300
VIEWERS_MAX_BYTES = 65536


def reply(status, body="", cors=False):
    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Vary": "Origin",
    }
    if cors:
        headers.update({
            "Access-Control-Allow-Origin": ORIGIN,
            "Access-Control-Allow-Methods": "POST, OPTIONS",
            "Access-Control-Allow-Headers": "Content-Type",
        })
    return {"statusCode": status, "headers": headers, "body": body, "isBase64Encoded": False}


def read_private_object(context, name, limit):
    token = context.token
    if isinstance(token, str):
        token = json.loads(token)
    request = urllib.request.Request(BUCKET_URL + name)
    request.add_unredirected_header("Authorization", "Bearer " + token["access_token"])
    with urllib.request.build_opener(NoRedirect()).open(request, timeout=4) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Object too large")
    return data


EXECUTION_POLICY = "execution/viewers.json"
EXECUTION_BOARD = "execution/manager-dashboard.json"
EXECUTION_MAX_AGE = 150


def execution_reply(view, context, user_id, now, cors):
    try:
        policy = json.loads(read_private_object(context, EXECUTION_POLICY, VIEWERS_MAX_BYTES))
        stamp, ids = policy["updated_at"], policy["max_user_ids"]
        if (type(stamp) is not int or not -15 <= now - stamp <= EXECUTION_MAX_AGE
                or not isinstance(ids, list)
                or not all(isinstance(uid, str) and re.fullmatch(r"[1-9][0-9]{0,18}", uid) for uid in ids)):
            return reply(503, cors=cors)
        if user_id not in ids:
            return reply(403, cors=cors)
        if view == "execution_access":
            return reply(200, '{"type":"execution_access","allowed":true}', cors)
        board = json.loads(read_private_object(context, EXECUTION_BOARD, MAX_SNAPSHOT_BYTES))
        if (board.get("type") != "execution" or type(board.get("checked_at")) is not int
                or board["checked_at"] != stamp or not isinstance(board.get("units"), list)
                or not all(isinstance(unit, str) for unit in board["units"])
                or not isinstance(board.get("tasks"), list) or not all(isinstance(task, dict) for task in board["tasks"])
                or datetime.fromisoformat(board["updated_at"]).tzinfo is None
                or date.fromisoformat(board["today"]).isoformat() != board["today"]):
            return reply(503, cors=cors)
        visible = {key: board[key] for key in ("type", "updated_at", "today", "units", "tasks")}
        return reply(200, json.dumps(visible, ensure_ascii=False, allow_nan=False), cors)
    except Exception:
        return reply(503, cors=cors)


def handler(event, context):
    headers = {str(k).lower(): v for k, v in (event.get("headers") or {}).items()}
    origin = headers.get("origin")
    cors = origin == ORIGIN
    if origin and not cors:
        return reply(403)
    method = event.get("httpMethod")
    if method == "OPTIONS":
        if cors and headers.get("access-control-request-method", "POST") == "POST":
            return reply(204, cors=True)
        return reply(403)
    if method != "POST":
        return reply(405, cors=cors)
    raw = event.get("body")
    try:
        if not isinstance(raw, str) or not raw or len(raw) > (MAX_INIT_DATA_BYTES * 4 // 3 + 4):
            return reply(401, cors=cors)
        if event.get("isBase64Encoded") is True:
            raw = base64.b64decode(raw, validate=True).decode("utf-8")
        if len(raw.encode("utf-8")) > MAX_INIT_DATA_BYTES:
            return reply(401, cors=cors)
    except (ValueError, UnicodeError, binascii.Error):
        return reply(401, cors=cors)
    # Reject missing or malformed authentication even before provisioning is complete.
    now = int(time.time())
    if "hash=" not in raw:
        return reply(401, cors=cors)
    try:
        key = bytes.fromhex(os.environ.get("SGSN_OKR_MAX_SIGNING_KEY", ""))
        if len(key) != 32:
            return reply(503, cors=cors)
        user_id = max_user_id(raw, key, now)
    except (ValueError, TypeError, UnicodeError):
        return reply(401, cors=cors)
    if user_id is None:
        return reply(401, cors=cors)
    query = event.get("queryStringParameters")
    view = query.get("view") if isinstance(query, dict) else None
    if view in ("execution_access", "execution"):
        return execution_reply(view, context, user_id, now, cors)
    try:
        policy = json.loads(read_private_object(context, VIEWERS_OBJECT, VIEWERS_MAX_BYTES))
        if type(policy["updated_at"]) is not int or not -60 <= now - policy["updated_at"] <= VIEWERS_MAX_AGE:
            return reply(503, cors=cors)
        users = policy["max_user_ids"]
        if not isinstance(users, list) or not all(isinstance(uid, str) for uid in users):
            return reply(503, cors=cors)
        allowed = allowed_viewers(",".join(users))
        if user_id not in allowed:
            return reply(403, cors=cors)
        data = read_private_object(context, "okr-snapshot.json", MAX_SNAPSHOT_BYTES).decode("utf-8")
        snapshot_updated(json.loads(data))
        return reply(200, data, cors)
    except Exception:
        # Never log initData, IAM tokens, credentials, IDs or document contents.
        return reply(503, cors=cors)
