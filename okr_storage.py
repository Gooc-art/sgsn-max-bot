"""Private OKR snapshots in Yandex Object Storage."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone


HOST = "storage.yandexcloud.net"
REGION = "ru-central1"
OBJECT_KEY = "okr-snapshot.json"
URL_LIFETIME = 180


@dataclass(frozen=True)
class Storage:
    bucket: str
    access_key: str
    secret_key: str
    object_key: str = OBJECT_KEY

    @property
    def path(self) -> str:
        return f"/{self.bucket}/{self.object_key}"

    @property
    def url(self) -> str:
        return f"https://{HOST}{self.path}"


def configured_storage() -> Storage | None:
    bucket = os.environ.get("SGSN_OKR_S3_BUCKET", "").strip()
    access_key = os.environ.get("SGSN_OKR_S3_ACCESS_KEY", "").strip()
    secret_key = os.environ.get("SGSN_OKR_S3_SECRET_KEY", "").strip()
    if not access_key or not secret_key or not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket):
        return None
    return Storage(bucket, access_key, secret_key)


def sigv4(
    storage: Storage, method: str, now: datetime, encoded_query: str, headers: dict[str, str], digest: str,
) -> tuple[str, str, str]:
    stamp = now.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    day = stamp[:8]
    scope = f"{day}/{REGION}/s3/aws4_request"
    signed_headers = ";".join(sorted(headers))
    header_values = "".join(f"{name}:{' '.join(headers[name].split())}\n" for name in sorted(headers))
    request = "\n".join((method, storage.path, encoded_query, header_values, signed_headers, digest))
    signed = "\n".join(("AWS4-HMAC-SHA256", stamp, scope, hashlib.sha256(request.encode()).hexdigest()))
    key = f"AWS4{storage.secret_key}".encode()
    for component in (day, REGION, "s3", "aws4_request"):
        key = hmac.digest(key, component.encode(), "sha256")
    return scope, signed_headers, hmac.digest(key, signed.encode(), "sha256").hex()


def signed_read_query(storage: Storage, now: datetime | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    stamp = now.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    query = {
        "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
        "X-Amz-Credential": f"{storage.access_key}/{stamp[:8]}/{REGION}/s3/aws4_request",
        "X-Amz-Date": stamp,
        "X-Amz-Expires": str(URL_LIFETIME),
        "X-Amz-SignedHeaders": "host",
    }
    encoded = urllib.parse.urlencode(sorted(query.items()), quote_via=urllib.parse.quote)
    _, _, signature = sigv4(storage, "GET", now, encoded, {"host": HOST}, "UNSIGNED-PAYLOAD")
    return f"{encoded}&X-Amz-Signature={signature}"


def launch_payload(storage: Storage, now: datetime | None = None) -> str:
    # Encode only the bucket and signed query so even a long bucket name fits MAX's 512-character limit.
    payload = base64.urlsafe_b64encode(f"{storage.bucket}?{signed_read_query(storage, now)}".encode()).decode().rstrip("=")
    if len(payload) > 512:
        raise ValueError("The OKR launch payload is too long")
    return payload


def put_snapshot(storage: Storage, snapshot: dict, max_bytes: int, opener: urllib.request.OpenerDirector) -> None:
    body = json.dumps(snapshot, ensure_ascii=False, allow_nan=False).encode()
    if len(body) > max_bytes:
        raise ValueError("OKR snapshot exceeds the size limit")
    now = datetime.now(timezone.utc)
    digest = hashlib.sha256(body).hexdigest()
    headers = {
        "host": HOST,
        "x-amz-content-sha256": digest,
        "x-amz-date": now.strftime("%Y%m%dT%H%M%SZ"),
    }
    scope, signed_headers, signature = sigv4(storage, "PUT", now, "", headers, digest)
    request = urllib.request.Request(
        storage.url, data=body, method="PUT",
        headers={**headers, "Content-Type": "application/json", "Cache-Control": "private, no-store"},
    )
    request.add_unredirected_header("Authorization", (
        f"AWS4-HMAC-SHA256 Credential={storage.access_key}/{scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    ))
    with opener.open(request, timeout=20) as response:
        if response.status != 200:
            raise RuntimeError(f"Unexpected OKR storage response {response.status}")
