from __future__ import annotations

import json
import os
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid


AUTH_KEY = os.environ.get("GIGACHAT_AUTH_KEY", "").strip()
SCOPE = os.environ.get("GIGACHAT_SCOPE", "GIGACHAT_API_PERS")
MODEL = os.environ.get("GIGACHAT_MODEL", "GigaChat")
CA_FILE = os.environ.get("GIGACHAT_CA_FILE") or None
OAUTH_URL = "https://ngw.devices.sberbank.ru:9443/api/v2/oauth"
COMPLETIONS_URL = "https://gigachat.devices.sberbank.ru/api/v1/chat/completions"
SYSTEM_PROMPT = (
    "Ты онлайн-консультант СГСН ЯНАО. Отвечай кратко и понятно на языке вопроса. "
    "По вопросам строительства уточняй исходные данные, если от них зависит ответ. "
    "Не выдумывай нормативные требования, номера пунктов СП или ГОСТ. "
    "Если не можешь подтвердить норму, скажи об этом и укажи, что нужно проверить."
)


class GigaChat:
    def __init__(self) -> None:
        self.access_token = ""
        self.expires_at = 0.0

    def request(self, url: str, data: bytes, headers: dict[str, str]) -> dict:
        request = urllib.request.Request(url, data=data, headers=headers)
        context = ssl.create_default_context()
        if CA_FILE:
            context.load_verify_locations(cafile=CA_FILE)
        with urllib.request.urlopen(request, timeout=20, context=context) as response:
            return json.load(response)

    def token(self) -> str:
        if self.access_token and time.time() + 30 < self.expires_at:
            return self.access_token
        data = self.request(
            OAUTH_URL,
            urllib.parse.urlencode({"scope": SCOPE}).encode(),
            {
                "Authorization": f"Basic {AUTH_KEY}",
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
                "RqUID": str(uuid.uuid4()),
            },
        )
        self.access_token = data["access_token"]
        self.expires_at = int(data["expires_at"]) / 1000
        return self.access_token

    def answer(self, messages: list[dict[str, str]]) -> str:
        body = json.dumps({
            "model": MODEL,
            "messages": [{"role": "system", "content": SYSTEM_PROMPT}, *messages],
            "max_tokens": 700,
        }).encode()
        try:
            result = self.request(
                COMPLETIONS_URL,
                body,
                {"Authorization": f"Bearer {self.token()}", "Content-Type": "application/json"},
            )
        except urllib.error.HTTPError as error:
            if error.code == 401:
                self.access_token = ""
            raise
        answer = result["choices"][0]["message"]["content"].strip()
        if not answer:
            raise ValueError("GigaChat returned an empty answer")
        return answer
