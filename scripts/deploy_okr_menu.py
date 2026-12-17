"""Provision and verify the OKR mini-app entry point from BOTSGSN."""

from __future__ import annotations

import hmac
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from connect_okr_storage import (
    APP_URL, BUCKET, OPENER, ORIGIN, SetupError, check_private, service_environment, signed_snapshot,
)

import okr_storage

FUNCTION_URL = "https://functions.yandexcloud.net/d4ek0hmsp38isbg3e535"
LOCKBOX_ROOT = "https://lockbox.api.cloud.yandex.net/lockbox/v1/secrets"
SIGNING_ENTRY = "SGSN_OKR_MAX_SIGNING_KEY"
VIEWERS_OBJECT = "okr-viewers.json"


def max_signing_key(env: dict[str, str]) -> bytes:
    token = os.environ.pop("SGSN_OKR_DEPLOY_MAX_TOKEN", "")
    if not token:
        raise SetupError("The repository Actions secret MAX_TOKEN is not available in this job.")
    live_token = env.get("MAX_TOKEN", "")
    if not hmac.compare_digest(token.encode(), live_token.encode()):
        raise SetupError("The repository MAX_TOKEN does not match the running bot.")
    return hmac.digest(b"WebAppData", token.encode(), "sha256")


def cloud_token() -> str:
    token = os.environ.pop("SGSN_OKR_DEPLOY_IAM_TOKEN", "").strip()
    if not token:
        raise SetupError("No Yandex IAM credential is bound to this job. Set SGSN_OKR_DEPLOY_IAM_TOKEN through Actions Secrets.")
    return token


def cloud_request(label: str, url: str, token: str, **kwargs) -> bytes:
    request = urllib.request.Request(url, **kwargs)
    request.add_unredirected_header("Authorization", f"Bearer {token}")
    try:
        with OPENER.open(request, timeout=15) as result:
            return result.read(131072)
    except urllib.error.HTTPError as error:
        raise SetupError(f"{label} returned HTTP {error.code}.") from None


def put_lockbox_key(key: bytes, token: str) -> None:
    secret_id = os.environ.get("SGSN_OKR_LOCKBOX_SECRET_ID", "").strip()
    if not re.fullmatch(r"[a-z0-9]{20}", secret_id):
        raise SetupError("Set the ID of sgsn-okr-max-signing in the repository variable SGSN_OKR_LOCKBOX_SECRET_ID.")
    url = f"{LOCKBOX_ROOT}/{secret_id}"
    metadata = cloud_request("Lockbox secret lookup", url, token)
    if json.loads(metadata).get("name") != "sgsn-okr-max-signing":
        raise SetupError("The configured Lockbox ID does not match sgsn-okr-max-signing.")
    payload = json.dumps({
        "description": "MAX OKR menu signing key from BOTSGSN deployment",
        "payloadEntries": [{"key": SIGNING_ENTRY, "textValue": key.hex()}],
    }).encode()
    result = cloud_request("Lockbox AddVersion", url + ":addVersion", token, data=payload,
                           headers={"Content-Type": "application/json"})
    operation = json.loads(result)
    operation_id = operation.get("id", "")
    for _ in range(12):
        if operation.get("done"):
            if operation.get("error"):
                raise SetupError("Lockbox AddVersion operation failed.")
            version_id = operation.get("response", {}).get("id", "")
            if not re.fullmatch(r"[a-z0-9]{20}", version_id):
                raise SetupError("Lockbox completed but did not return a version ID.")
            print(f"::notice::Lockbox version ID: {version_id}. Bind its {SIGNING_ENTRY} entry to the function.")
            return
        if not re.fullmatch(r"[a-z0-9]{20}", operation_id):
            break
        time.sleep(2)
        result = cloud_request("Lockbox operation lookup",
                               f"https://operation.api.cloud.yandex.net/operations/{operation_id}", token)
        operation = json.loads(result)
    raise SetupError("Lockbox did not confirm the new version. Check the last version before repeating the write.")


def live_viewers(env: dict[str, str]) -> set[str]:
    storage = okr_storage.Storage(
        BUCKET, env.get("SGSN_OKR_S3_ACCESS_KEY", ""), env.get("SGSN_OKR_S3_SECRET_KEY", ""), VIEWERS_OBJECT,
    )
    if env.get("SGSN_OKR_S3_BUCKET") != BUCKET or not storage.access_key or not storage.secret_key:
        raise SetupError("The running bot has no credentials for the private OKR bucket.")
    check_private(storage)
    status, _, body = signed_snapshot(storage)
    if status != 200:
        raise SetupError(f"Signed read of the bot's published viewer list returned HTTP {status}.")
    policy = json.loads(body)
    updated = policy.get("updated_at")
    users = policy.get("max_user_ids")
    if (type(updated) is not int or not -60 <= time.time() - updated <= 120
            or not isinstance(users, list)
            or not all(isinstance(uid, str) and re.fullmatch(r"[1-9][0-9]{0,18}", uid) for uid in users)):
        raise SetupError("The private viewer list is stale or malformed.")
    print("::notice::The running bot published a fresh viewer list in the private bucket. Anonymous read denied.")
    return set(users)


def function_response(body: bytes, *, origin: bool = True) -> tuple[int, str | None, str]:
    headers = {"Content-Type": "text/plain;charset=UTF-8"}
    if origin:
        headers["Origin"] = ORIGIN
    request = urllib.request.Request(FUNCTION_URL, data=body, headers=headers)
    try:
        with OPENER.open(request, timeout=15) as response:
            return response.status, response.headers.get("Access-Control-Allow-Origin"), ""
    except urllib.error.HTTPError as error:
        with error:
            received = error.read(4096).lower()
            detail = ""
            if error.headers.get("X-Mitmproxy-Blocked-Reason") or b"proxy" in received:
                detail = ", proxy rejection"
            elif error.headers.get("Cache-Control") == "private, no-store" and not received:
                detail = ", empty application response"
            elif b"permission denied" in received or b"permission to invoke" in received:
                detail = ", invocation permission denied"
            elif b"<html" in received or b"<!doctype html" in received:
                detail = ", HTML error page"
            return error.code, error.headers.get("Access-Control-Allow-Origin"), detail


def check_function(body: bytes, expected: int) -> None:
    status, origin, detail = function_response(body)
    if status != expected or origin != ORIGIN:
        received = f"HTTP {status}{detail} ({'expected' if origin == ORIGIN else 'missing or incorrect'} CORS)"
        if expected == 401:
            direct, _, direct_detail = function_response(body, origin=False)
            received += f". Without Origin the response was HTTP {direct}{direct_detail}"
        raise SetupError(f"OKR function expected HTTP {expected} with CORS, got {received}.")
    print(f"::notice::OKR function returned HTTP {expected} with CORS.")


def verify_menu(env: dict[str, str]) -> None:
    users = live_viewers(env)
    check_function(b"user=1", 401)
    key = max_signing_key(env)
    user_id = 2**63 - 1
    while str(user_id) in users:
        user_id -= 1
    fields = {"auth_date": str(int(time.time())), "user": json.dumps({"id": user_id})}
    canonical = "\n".join(f"{name}={value}" for name, value in sorted(fields.items()))
    signature = hmac.digest(key, canonical.encode(), "sha256").hex()
    check_function(urllib.parse.urlencode({**fields, "hash": signature}).encode(), 403)


def publish_page(token: str) -> None:
    with tempfile.TemporaryDirectory() as directory:
        output = Path(directory) / "okr.html"
        subprocess.run([sys.executable, "-B", str(Path(__file__).with_name("build_okr_static.py")),
                        FUNCTION_URL, "--output", str(output)], check=True)
        html = output.read_bytes()
    cloud_request("Public OKR HTML upload", "https://storage.yandexcloud.net/sgsnsudservice/okr.html",
                  token, method="PUT", data=html, headers={
                      "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-cache",
                  })
    with OPENER.open(APP_URL, timeout=15) as result:
        if result.headers.get_content_type() != "text/html" or result.read(len(html) + 1) != html:
            raise SetupError("The updated page could not be verified at the registered public URL.")
    print("::notice::Updated OKR HTML verified at the existing public URL.")


def main() -> None:
    if sys.argv[1:] not in (["menu_key"], ["menu_check"], ["menu_publish"]):
        raise SetupError("Use menu_key, menu_check, or menu_publish.")
    env = service_environment()
    if sys.argv[1:] == ["menu_key"]:
        put_lockbox_key(max_signing_key(env), cloud_token())
    else:
        verify_menu(env)
        if sys.argv[1:] == ["menu_publish"]:
            publish_page(cloud_token())


if __name__ == "__main__":
    try:
        main()
    except SetupError as error:
        print(f"::error::{error}")
        raise SystemExit(1) from None
    except Exception as error:
        print(f"::error::OKR menu deployment failed ({type(error).__name__}).")
        raise SystemExit(1) from None
