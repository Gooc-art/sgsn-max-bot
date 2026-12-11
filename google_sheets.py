from __future__ import annotations

import base64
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

import employee_registry


SPREADSHEET_ID = os.environ.get("SGSN_GOOGLE_SPREADSHEET_ID", "").strip()
CREDENTIALS_FILE = os.environ.get("SGSN_GOOGLE_CREDENTIALS_FILE", "").strip()
TAB_ID = os.environ.get("SGSN_GOOGLE_TAB_ID", "0").strip()
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/spreadsheets"
SYNC_INTERVAL_SECONDS = 60


def enabled() -> bool:
    return bool(SPREADSHEET_ID and CREDENTIALS_FILE)


def base64url(data: bytes) -> bytes:
    return base64.urlsafe_b64encode(data).rstrip(b"=")


class GoogleSheets:
    def __init__(self) -> None:
        self.access_token = ""
        self.expires_at = 0.0

    def access(self) -> str:
        now = int(time.time())
        if self.access_token and now + 60 < self.expires_at:
            return self.access_token
        account = json.loads(Path(CREDENTIALS_FILE).expanduser().read_text(encoding="utf-8"))
        if account.get("type") != "service_account":
            raise ValueError("Google Sheets requires a service account")
        claims = {
            "iss": account["client_email"],
            "scope": SCOPE,
            "aud": TOKEN_URL,
            "iat": now,
            "exp": now + 3600,
        }
        assertion = b".".join([
            base64url(b'{"alg":"RS256","typ":"JWT"}'),
            base64url(json.dumps(claims).encode()),
        ])
        with tempfile.TemporaryDirectory() as temp:
            key = Path(temp) / "account.pem"
            key.touch(mode=0o600)
            key.write_text(account["private_key"], encoding="utf-8")
            signature = subprocess.run(
                ["openssl", "dgst", "-sha256", "-sign", str(key)],
                input=assertion,
                capture_output=True,
                timeout=5,
                check=True,
            ).stdout
        data = urllib.parse.urlencode({
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion": assertion + b"." + base64url(signature),
        }).encode()
        request = urllib.request.Request(
            TOKEN_URL, data=data, headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        with urllib.request.urlopen(request, timeout=15) as response:
            token = json.load(response)
        self.access_token = token["access_token"]
        self.expires_at = now + int(token["expires_in"])
        return self.access_token

    def write(self, rows: list[list[str]]) -> None:
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", SPREADSHEET_ID) or not re.fullmatch(r"[0-9]+", TAB_ID):
            raise ValueError("Invalid Google spreadsheet or tab identifier")
        # A single batch replaces values in A:C on the dedicated tab and clears stale rows.
        data = {"requests": [{"updateCells": {
            "range": {"sheetId": int(TAB_ID), "startRowIndex": 0, "startColumnIndex": 0, "endColumnIndex": 3},
            "rows": [
                {"values": [{"userEnteredValue": {"stringValue": value}} for value in row]}
                for row in rows
            ],
            "fields": "userEnteredValue",
        }}]}
        request = urllib.request.Request(
            f"https://sheets.googleapis.com/v4/spreadsheets/{SPREADSHEET_ID}:batchUpdate",
            data=json.dumps(data).encode(),
            headers={"Content-Type": "application/json"},
        )
        request.add_unredirected_header("Authorization", f"Bearer {self.access()}")
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                response.read()
        except urllib.error.HTTPError as error:
            if error.code == 401:
                self.access_token = ""
            raise


def registered_rows() -> list[list[str]]:
    header, *rows = employee_registry.comparison_rows()
    return [header, *(row for row in rows if row[1])]


def sync_forever() -> None:
    client = GoogleSheets()
    last_synced = None
    while True:
        try:
            rows = registered_rows()
            if rows != last_synced:
                client.write(rows)
                last_synced = rows
                print("Google Sheets: employee list synced", file=sys.stderr)
        except Exception as error:
            # Keep employee data, credentials and Google response bodies out of the service log.
            status = f" HTTP {error.code}" if isinstance(error, urllib.error.HTTPError) else ""
            print(f"Google Sheets sync failed: {type(error).__name__}{status}", file=sys.stderr)
        time.sleep(SYNC_INTERVAL_SECONDS)
