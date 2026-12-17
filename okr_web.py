"""Private MAX mini-app for a Yandex Cloud host behind HTTPS."""
from __future__ import annotations

import hmac
import json
import os
import re
import threading
import time
import urllib.parse
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from okr_data import MAX_SNAPSHOT_BYTES, YEAR, allowed_viewers, read_snapshot, write_snapshot


APP_DIR = Path(__file__).with_name("okr_app")
AUTH_WINDOW_SECONDS = 3600
MAX_INIT_DATA_BYTES = 16384
FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/dashboard.js": ("dashboard.js", "text/javascript; charset=utf-8"),
}


def max_user_id(raw: str, signing_key: bytes, now: int) -> str | None:
    try:
        pairs = urllib.parse.parse_qsl(raw, strict_parsing=True, errors="strict", max_num_fields=32, keep_blank_values=True)
        fields = dict(pairs)
        if len(pairs) != len(fields):
            return None
        signature = fields.pop("hash")
        if not re.fullmatch(r"[a-fA-F0-9]{64}", signature):
            return None
        content = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
        expected = hmac.digest(signing_key, content.encode(), "sha256").hex()
        if not hmac.compare_digest(signature.lower(), expected):
            return None
        issued = int(fields["auth_date"])
        if not -60 <= now - issued <= AUTH_WINDOW_SECONDS:
            return None
        user_id = json.loads(fields["user"])["id"]
        if type(user_id) is int and user_id > 0:
            return str(user_id)
    except (ValueError, KeyError, TypeError):
        return None
    return None


def snapshot_updated(snapshot: object) -> datetime:
    if not isinstance(snapshot, dict) or snapshot.get("year") != YEAR:
        raise ValueError("Invalid OKR snapshot")
    for section in ("quality", "orders", "builders"):
        if not isinstance(snapshot.get(section), dict) or not isinstance(snapshot[section].get("records"), list):
            raise ValueError("Missing OKR section")
    stamp = datetime.fromisoformat(snapshot["updated_at"])
    if stamp.tzinfo is None:
        raise ValueError("Missing snapshot timezone")
    return stamp


def make_handler(signing_key: bytes, viewers: set[str], ingest_token: str, data_file: Path) -> type[BaseHTTPRequestHandler]:
    update_lock = threading.Lock()
    token_header = f"Bearer {ingest_token}".encode()

    class DashboardHandler(BaseHTTPRequestHandler):
        def log_message(self, _format: str, *args: object) -> None:
            # Authorization data and incoming snapshots are deliberately excluded from logs.
            return

        def setup(self) -> None:
            super().setup()
            self.connection.settimeout(15)

        def reply(self, status: int, content: bytes = b"", content_type: str = "application/json; charset=utf-8") -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' https://st.max.ru; style-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'; base-uri 'none'")
            self.end_headers()
            if content:
                self.wfile.write(content)

        def load_body(self, limit: int) -> bytes:
            if self.headers.get("Transfer-Encoding"):
                raise ValueError("Unexpected transfer encoding")
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= limit:
                raise ValueError("Invalid content length")
            body = self.rfile.read(length)
            if len(body) != length:
                raise ValueError("Incomplete request")
            return body

        def do_GET(self) -> None:
            path = urllib.parse.urlsplit(self.path).path
            if path == "/healthz":
                self.reply(200, b'{"ok":true}')
            elif path in FILES:
                filename, content_type = FILES[path]
                self.reply(200, (APP_DIR / filename).read_bytes(), content_type)
            else:
                self.reply(404)

        def do_POST(self) -> None:
            if self.path == "/api/dashboard":
                try:
                    raw = self.load_body(MAX_INIT_DATA_BYTES).decode()
                except (ValueError, OSError):
                    self.reply(400)
                    return
                user_id = max_user_id(raw, signing_key, int(time.time()))
                if user_id is None:
                    self.reply(401)
                elif user_id not in viewers:
                    self.reply(403)
                elif (snapshot := read_snapshot(data_file)) is None:
                    self.reply(503)
                else:
                    self.reply(200, json.dumps(snapshot, ensure_ascii=False).encode())
            elif self.path == "/api/sync":
                if not hmac.compare_digest(self.headers.get("Authorization", "").encode(), token_header):
                    self.reply(403)
                    return
                try:
                    incoming = json.loads(self.load_body(MAX_SNAPSHOT_BYTES))
                    updated = snapshot_updated(incoming)
                except (KeyError, TypeError, ValueError, OSError):
                    self.reply(400)
                    return
                with update_lock:
                    current = read_snapshot(data_file)
                    if current is None or updated > snapshot_updated(current):
                        write_snapshot(data_file, incoming)
                self.reply(204)
            else:
                self.reply(404)

    return DashboardHandler


def main() -> None:
    try:
        signing_key = bytes.fromhex(os.environ.get("SGSN_OKR_MAX_SIGNING_KEY", ""))
    except ValueError:
        signing_key = b""
    viewers = allowed_viewers(os.environ.get("SGSN_OKR_ALLOWED_USER_IDS", ""))
    ingest_token = os.environ.get("SGSN_OKR_INGEST_TOKEN", "").strip()
    if len(signing_key) != 32 or not viewers or len(ingest_token) < 32:
        raise SystemExit("Set the OKR signing key, viewer IDs and ingestion token")
    data_file = Path(os.environ.get("SGSN_OKR_SNAPSHOT_PATH", "~/.local/state/sgsn-okr/snapshot.json")).expanduser()
    handler = make_handler(signing_key, viewers, ingest_token, data_file)
    with ThreadingHTTPServer((os.environ.get("SGSN_OKR_BIND", "127.0.0.1"), int(os.environ.get("SGSN_OKR_PORT", "8086"))), handler) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
