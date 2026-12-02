"""Источник писем: IMAP, только чтение.

INBOX открывается в режиме readonly, письма читаются через BODY.PEEK[] —
флаг «прочитано» не ставится, ничего не удаляется и не отправляется.
Ящики описываются в .env так же, как в mail_check:  <KEY>_USER, <KEY>_PASSWORD, <KEY>_HOST.
"""
from __future__ import annotations

import imaplib
import os
import re
from datetime import datetime, timezone
from email import message_from_bytes, policy
from email.message import EmailMessage
from email.utils import getaddresses, parsedate_to_datetime

from ..models import Email

DEFAULT_HOSTS = {"GMAIL": "imap.gmail.com", "YANDEX": "imap.yandex.ru", "HSE": "imap.yandex.ru",
                 "INBOX": "imap.mail.ru", "CORP": "imap.mail.ru"}


def _text_body(msg: EmailMessage) -> str:
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    text = part.get_content()
    if part.get_content_type() == "text/html":
        text = re.sub(r"(?is)<(script|style).*?</\1>", " ", text)
        text = re.sub(r"(?s)<[^>]+>", " ", text)
    return re.sub(r"[ \t]+", " ", text).strip()


def to_email(raw: bytes, mailbox: str) -> Email | None:
    msg = message_from_bytes(raw, policy=policy.default)
    body = _text_body(msg)
    if not body:
        return None
    try:
        sent = parsedate_to_datetime(msg["Date"])
    except (TypeError, ValueError):
        sent = datetime.now(timezone.utc)
    return Email(
        id=(msg["Message-ID"] or f"{mailbox}-{hash(raw)}").strip("<>"),
        date=sent,
        sender=str(msg["From"] or ""),
        to=[a for _, a in getaddresses([str(msg["To"] or "")]) if a],
        cc=[a for _, a in getaddresses([str(msg["Cc"] or "")]) if a],
        subject=str(msg["Subject"] or ""),
        body=body,
        mailbox=mailbox,
    )


def fetch_recent(box: str, n: int = 10) -> list[Email]:
    """Последние n писем из INBOX ящика `box` (GMAIL, YANDEX, HSE, INBOX, CORP)."""
    user = os.environ.get(f"{box}_USER")
    password = os.environ.get(f"{box}_PASSWORD")
    host = os.environ.get(f"{box}_HOST") or DEFAULT_HOSTS.get(box)
    if not (user and password and host):
        raise RuntimeError(f"в .env нет {box}_USER / {box}_PASSWORD / {box}_HOST")
    conn = imaplib.IMAP4_SSL(host, int(os.environ.get(f"{box}_PORT", "993")), timeout=30)
    try:
        conn.login(user, password)
        typ, data = conn.select("INBOX", readonly=True)
        if typ != "OK":
            raise RuntimeError(f"{box}: нет доступа к INBOX")
        total = int(data[0])
        if not total:
            return []
        typ, msgs = conn.fetch(f"{max(1, total - n + 1)}:{total}", "(BODY.PEEK[])")
        emails = [to_email(item[1], box) for item in msgs if isinstance(item, tuple)]
        return [e for e in reversed(emails) if e]
    finally:
        try:
            conn.logout()
        except Exception:  # noqa: BLE001
            pass
