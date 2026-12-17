"""Connect the BOTSGSN service to the private OKR bucket from the deploy workflow."""
from __future__ import annotations

import base64
import errno
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from xml.etree import ElementTree

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import max_bot
import okr_data
import okr_storage

SERVICE = "sgsn-max-bot.service"
BUCKET = "sgsnsudservice-data"
ORIGIN = "https://sgsnsudservice.storage.yandexcloud.net"
APP_URL = f"{ORIGIN}/okr.html"
ENV_FILE = okr_data.STATE_DIR / "okr-storage.env"
DROP_IN = Path.home() / ".config" / "systemd" / "user" / f"{SERVICE}.d" / "zz-okr-object-storage.conf"
OPENER = urllib.request.build_opener(okr_data.NoRedirect())
STORAGE_ERRORS = {
    "AccessDenied", "AuthorizationHeaderMalformed", "ExpiredToken", "InvalidAccessKeyId",
    "InvalidArgument", "InvalidRequest", "InvalidToken", "NoSuchBucket", "NoSuchKey",
    "RequestTimeTooSkewed", "SignatureDoesNotMatch", "XAmzContentSHA256Mismatch",
}


class SetupError(Exception):
    pass


def service_environment() -> dict[str, str]:
    pid = int(subprocess.check_output(
        ["systemctl", "--user", "show", SERVICE, "--property=MainPID", "--value"], text=True
    ))
    if pid <= 0:
        raise SetupError("The bot is not running on BOTSGSN.")
    entries = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
    return dict(entry.decode().split("=", 1) for entry in entries if b"=" in entry)


def get(url: str, *, origin: bool = False, preflight: bool = False, limit: int = 0) -> tuple[int, str, bytes]:
    headers = {"Origin": ORIGIN} if origin else {}
    if preflight:
        headers["Access-Control-Request-Method"] = "GET"
    request = urllib.request.Request(url, headers=headers, method="OPTIONS" if preflight else "GET")
    try:
        with OPENER.open(request, timeout=12) as result:
            return result.status, result.headers.get("Access-Control-Allow-Origin", ""), result.read(limit)
    except urllib.error.HTTPError as error:
        return error.code, "", error.read(8192)


def storage_error(body: bytes) -> str:
    try:
        code = ElementTree.fromstring(body).findtext("Code")
    except ElementTree.ParseError:
        return ""
    return f", {code}" if code in STORAGE_ERRORS else ""


def signed_snapshot(storage: okr_storage.Storage) -> tuple[int, str, bytes]:
    payload = okr_storage.launch_payload(storage)
    _, query = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)).decode().split("?", 1)
    return get(f"{storage.url}?{query}", origin=True, limit=okr_data.MAX_SNAPSHOT_BYTES + 1)


def check_private(storage: okr_storage.Storage) -> None:
    if get(storage.url)[0] not in {403, 404}:
        raise SetupError("The snapshot must be inaccessible without a signed link.")


def bot_username(env: dict[str, str]) -> str:
    max_bot.TOKEN = env.get("MAX_TOKEN", "")
    max_bot.API_BASE = env.get("MAX_API_BASE", max_bot.API_BASE)
    username = str(max_bot.request("GET", "/me").get("username") or "").removeprefix("@")
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", username):
        raise SetupError("MAX did not return a bot username.")
    return username


def check() -> str:
    env = service_environment()
    username = bot_username(env)
    status, _, page = get(APP_URL, limit=100000)
    if status != 200 or b'meta name="okr-object-storage"' not in page:
        raise SetupError("The public OKR HTML is missing or has the wrong format.")
    if not okr_data.read_snapshot(okr_data.SNAPSHOT):
        raise SetupError("The local OKR snapshot is missing.")
    storage = okr_storage.Storage(BUCKET, "", "")
    check_private(storage)
    status, origin, _ = get(storage.url, origin=True, preflight=True)
    if status != 200 or origin != ORIGIN:
        raise SetupError("The private bucket does not allow GET from the OKR web page.")
    print("::notice::BOTSGSN bot, public HTML, local snapshot and CORS are ready; anonymous snapshot request denied.")
    keys_present = all(env.get(name) for name in ("SGSN_OKR_S3_ACCESS_KEY", "SGSN_OKR_S3_SECRET_KEY"))
    print(f"::notice::Bucket credentials in the running service: {'configured' if keys_present else 'pending'}.")
    return username


def write_private(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(content)
            handle.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def restart_bot() -> None:
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "--user", "restart", SERVICE], check=True)


def previous_content(path: Path, label: str) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as error:
        raise SetupError(f"Could not read the previous {label} ({errno.errorcode.get(error.errno)}).") from None


def install_settings(path: Path, content: bytes, label: str) -> None:
    try:
        write_private(path, content)
    except OSError as error:
        raise SetupError(f"Could not write the {label} ({errno.errorcode.get(error.errno)}).") from None


def check_live_snapshot(storage: okr_storage.Storage, settings: dict[str, str]) -> None:
    live = service_environment()
    if any(live.get(name) != value for name, value in settings.items()):
        raise SetupError("The active bot did not load the OKR settings.")
    for _ in range(10):
        status, origin, body = signed_snapshot(storage)
        local = okr_data.read_snapshot(okr_data.SNAPSHOT)
        if status == 200 and local and json.loads(body) == local:
            if origin != ORIGIN:
                raise SetupError("The signed snapshot response has an incorrect CORS origin.")
            check_private(storage)
            print("::notice::The bot's live snapshot is present. Signed read and CORS passed; anonymous access denied.")
            return
        time.sleep(2)
    raise SetupError("The bot did not publish its current snapshot within the deployment check.")


def connect(username: str, access_key: str, secret_key: str) -> None:
    if not all(re.fullmatch(r"[A-Za-z0-9._+/=-]+", value) for value in (access_key, secret_key)):
        raise SetupError("Set the two Object Storage values in GitHub Actions Secrets.")
    storage = okr_storage.Storage(BUCKET, access_key, secret_key)
    status, origin, body = signed_snapshot(storage)
    if status == 404:
        okr_storage.put_snapshot(storage, {"check": "okr-storage"}, okr_data.MAX_SNAPSHOT_BYTES, OPENER)
        status, origin, body = signed_snapshot(storage)
    if status != 200:
        raise SetupError(f"Object Storage signed read failed (HTTP {status}{storage_error(body)}).")
    if origin != ORIGIN:
        raise SetupError("Object Storage signed read succeeded but the response is missing the expected CORS origin.")
    check_private(storage)
    print("::notice::The credentials can read the private bucket snapshot with the expected CORS origin.")

    settings = {
        "SGSN_OKR_WEB_URL": APP_URL,
        "SGSN_OKR_MAX_BOT_USERNAME": username,
        "SGSN_OKR_S3_BUCKET": BUCKET,
        "SGSN_OKR_S3_ACCESS_KEY": access_key,
        "SGSN_OKR_S3_SECRET_KEY": secret_key,
    }
    env_content = "".join(f"{name}={value}\n" for name, value in settings.items()).encode()
    files = (
        (ENV_FILE, env_content, "bot environment file"),
        (DROP_IN, b"[Service]\nEnvironmentFile=%h/.config/sgsn-max-bot/okr-storage.env\n", "systemd drop-in"),
    )
    previous = {path: previous_content(path, label) for path, _, label in files}
    installed = []
    try:
        for path, content, label in files:
            install_settings(path, content, label)
            installed.append(path)
        restart_bot()
        check_live_snapshot(storage, settings)
    except Exception:
        for path in reversed(installed):
            try:
                content = previous[path]
                if content is None:
                    path.unlink(missing_ok=True)
                else:
                    write_private(path, content)
            except OSError:
                print("::error::Failed to restore one of the previous bot settings.")
        if len(installed) == len(files):
            try:
                restart_bot()
            except subprocess.CalledProcessError:
                print("::error::Failed to restart the bot after restoring its previous settings.")
        raise


def main() -> None:
    access_key = os.environ.pop("SGSN_OKR_DEPLOY_ACCESS_KEY", "").strip()
    secret_key = os.environ.pop("SGSN_OKR_DEPLOY_SECRET_KEY", "").strip()
    try:
        mode = sys.argv[1:]
        if mode not in (["check"], ["connect"]):
            raise SetupError("Use check or connect.")
        username = check()
        if mode == ["connect"]:
            connect(username, access_key, secret_key)
    except SetupError as error:
        print(f"::error::{error}")
        raise SystemExit(str(error)) from None
    except urllib.error.HTTPError as error:
        message = f"OKR setup request failed (HTTP {error.code}{storage_error(error.read(8192))})."
        print(f"::error::{message}")
        raise SystemExit(message) from None
    except Exception as error:
        print(f"::error::OKR setup failed ({type(error).__name__}).")
        raise SystemExit(f"OKR setup failed ({type(error).__name__}).") from None


if __name__ == "__main__":
    main()
