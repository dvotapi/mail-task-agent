"""Общий интерфейс работы с почтовым ящиком.

Агент с ящиком напрямую не работает: он только предлагает действия.
Читает почту сборщик (ключ только на чтение), меняет — исполнитель после подтверждения
человека (ключ с правом mail.organize). Отправки и удаления в интерфейсе нет совсем.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from ..models import Email


class MailError(RuntimeError):
    def __init__(self, message: str, code: str = "mail_error"):
        super().__init__(message)
        self.code = code


@dataclass
class MailMessage:
    id: str                       # ID письма у провайдера (у Fluxmail не меняется при перемещении)
    account_id: str
    folder: str
    sender: str
    to: list[str]
    cc: list[str]
    subject: str
    date: datetime
    body: str = ""
    message_id: str | None = None  # заголовок Message-ID
    attachments: list[dict] = field(default_factory=list)

    def to_email(self) -> Email:
        """Письмо в формате, который понимает агент."""
        return Email.model_validate({
            "id": self.id, "date": self.date, "from": self.sender, "to": self.to, "cc": self.cc,
            "subject": self.subject, "body": self.body or "(пустое письмо)",
            "mailbox": self.account_id, "folder": self.folder,
            "attachments": [a.get("filename", "") for a in self.attachments
                            if a.get("disposition") != "inline"],
        })


@dataclass
class ModifyResult:
    succeeded: list[str]
    failed: list[dict]
    uncertain: list[str]

    @property
    def ok(self) -> bool:
        return bool(self.succeeded) and not self.failed and not self.uncertain


class MailClient(Protocol):
    account_id: str

    def list_folders(self) -> list[dict]: ...

    def list_messages(self, folder: str, page_size: int = 20, after: str | None = None) -> list[MailMessage]:
        """Заголовки писем папки (без тела), новые сверху."""

    def get_message(self, message_id: str) -> MailMessage: ...

    def move(self, message_ids: list[str], folder: str) -> ModifyResult: ...

    def archive(self, message_ids: list[str]) -> ModifyResult: ...
