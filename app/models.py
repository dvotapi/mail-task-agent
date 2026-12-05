"""Письмо — вход агента."""
from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path

from pydantic import BaseModel, Field


class Email(BaseModel):
    id: str = Field(..., description="идентификатор письма (Message-ID или свой)")
    date: datetime = Field(..., description="дата отправки — от неё считаются относительные сроки")
    sender: str = Field(..., alias="from")
    to: list[str] = Field(default_factory=list)
    cc: list[str] = Field(default_factory=list)
    subject: str = ""
    body: str = Field(..., min_length=1)
    mailbox: str | None = None    # из какого ящика пришло (для IMAP-источника)
    folder: str | None = None     # в какой папке лежит сейчас
    attachments: list[str] = Field(default_factory=list)  # имена вложений

    model_config = {"populate_by_name": True}

    @property
    def sent_on(self) -> date:
        return self.date.date()

    @classmethod
    def from_file(cls, path: str | Path) -> "Email":
        return cls.model_validate(json.loads(Path(path).read_text(encoding="utf-8")))
