"""Клиент REST API Fluxmail (https://fluxmail.ai/docs/rest-api, схема /api/v1/openapi.json).

Используется только чтение и два действия: move и archive. Отправки, корзины и удаления
в клиенте нет — даже если ключу случайно выдали лишние права.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from html import unescape

import httpx

from .base import MailError, MailMessage, ModifyResult

ALLOWED_ACTIONS = {"move", "archive"}


def _addr(a: dict | None) -> str:
    if not a:
        return ""
    name, email = a.get("name"), a.get("email", "")
    return f"{name} <{email}>" if name and name != email else email


def _date(value: str | None) -> datetime:
    if not value:
        return datetime.now(timezone.utc)
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def html_to_text(html: str) -> str:
    """Для писем только с HTML: убрать скрипты, стили и теги, оставить текст."""
    html = re.sub(r"(?is)<(script|style).*?</\1>", " ", html or "")
    html = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>", "\n", html)
    text = unescape(re.sub(r"(?s)<[^>]+>", " ", html))
    text = re.sub(r"[ \t\xa0]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


def to_mail_message(d: dict) -> MailMessage:
    body = d.get("body") or {}
    headers = d.get("headers") or {}
    return MailMessage(
        id=d["id"],
        account_id=d.get("accountId", ""),
        folder=(d.get("folder") or {}).get("id", ""),
        sender=_addr(d.get("from")),
        to=[x.get("email", "") for x in d.get("to") or []],
        cc=[x.get("email", "") for x in d.get("cc") or []],
        subject=d.get("subject", ""),
        date=_date(d.get("date")),
        body=body.get("text") or html_to_text(body.get("html") or ""),
        message_id=next((v for k, v in headers.items() if k.lower() == "message-id"), None),
        attachments=d.get("attachments") or [],
    )


class FluxmailClient:
    def __init__(self, base_url: str, api_key: str, account_id: str, timeout: float = 60.0,
                 http: httpx.Client | None = None):
        if not (base_url and api_key and account_id):
            raise MailError("не заданы FLUXMAIL_API_URL, ключ или FLUXMAIL_ACCOUNT_ID", "config")
        self.base = base_url.rstrip("/")
        self.account_id = account_id
        self._http = http or httpx.Client(timeout=timeout, trust_env=False)
        self._headers = {"Authorization": f"Bearer {api_key}"}

    def _req(self, method: str, path: str, **kw) -> dict:
        try:
            r = self._http.request(method, f"{self.base}{path}", headers=self._headers, **kw)
        except httpx.HTTPError as e:
            raise MailError(f"Fluxmail недоступен: {e}", "unavailable") from e
        try:
            data = r.json()
        except ValueError:
            data = {}
        if r.status_code >= 400:
            err = data.get("error", {}) if isinstance(data, dict) else {}
            raise MailError(f"Fluxmail {r.status_code}: {err.get('message', r.text[:200])}",
                            err.get("code", f"http_{r.status_code}"))
        return data

    def _acc(self, suffix: str) -> str:
        return f"/accounts/{self.account_id}{suffix}"

    # ---------- чтение ----------
    def list_folders(self) -> list[dict]:
        return self._req("GET", self._acc("/folders"))["data"]

    def list_messages(self, folder: str, page_size: int = 20, after: str | None = None) -> list[MailMessage]:
        params = {"folder": folder, "pageSize": str(max(1, min(page_size, 100)))}
        if after:
            params["after"] = after
        return [to_mail_message(m) for m in self._req("GET", self._acc("/messages"), params=params)["data"]]

    def get_message(self, message_id: str) -> MailMessage:
        data = self._req("GET", self._acc(f"/messages/{message_id}"), params={"includeHeaders": "true"})
        return to_mail_message(data["data"])

    # ---------- действия ----------
    def _modify(self, action: str, ids: list[str], folder: str | None = None) -> ModifyResult:
        if action not in ALLOWED_ACTIONS:
            raise MailError(f"действие {action} запрещено", "forbidden_action")
        body: dict = {"messageIds": ids, "action": action}
        if folder:
            body["folder"] = folder
        d = self._req("POST", self._acc("/messages/actions"), json=body)["data"]
        return ModifyResult(d.get("succeededIds", []), d.get("failed", []), d.get("uncertainIds", []))

    def move(self, message_ids: list[str], folder: str) -> ModifyResult:
        return self._modify("move", message_ids, folder)

    def archive(self, message_ids: list[str]) -> ModifyResult:
        return self._modify("archive", message_ids)
