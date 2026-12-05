"""Какие папки разрешены агенту. Проверяется в коде дважды: в инструменте агента
и в исполнителе перед действием с ящиком.

Список папок с описаниями хранится в JSON (config/folders.json):
{
  "archive": {"allowed": true, "description": "рассылки и уведомления, не требующие действий"},
  "source_folders": ["INBOX"],
  "folders": [{"folder": "INBOX|Покупки", "description": "заказы, доставка, пункты выдачи"}, ...]
}
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from ..config import ROOT

# папки, куда агент не может переместить письмо ни при каких настройках
NEVER = {"trash", "spam", "удаленные", "удалённые", "спам", "корзина", "deleted messages", "junk", "sent",
         "отправленные", "drafts", "черновики"}


class PolicyError(ValueError):
    pass


@dataclass
class MailPolicy:
    folders: dict[str, str] = field(default_factory=dict)   # путь папки → описание
    allow_archive: bool = True
    archive_description: str = "рассылки и уведомления, не требующие действий"
    source_folders: list[str] = field(default_factory=lambda: ["INBOX"])

    @classmethod
    def load(cls, path: str | Path | None = None) -> "MailPolicy":
        p = Path(path) if path else ROOT / "config" / "folders.json"
        if not p.is_absolute():
            p = ROOT / p
        data = json.loads(p.read_text(encoding="utf-8"))
        folders = {f["folder"]: f.get("description", "") for f in data.get("folders", [])}
        bad = [f for f in folders if f.split("|")[-1].strip().lower() in NEVER]
        if bad:
            raise PolicyError(f"в списке разрешённых папок запрещённые: {bad}")
        arch = data.get("archive", {})
        return cls(folders=folders, allow_archive=bool(arch.get("allowed", True)),
                   archive_description=arch.get("description", cls.archive_description),
                   source_folders=data.get("source_folders", ["INBOX"]))

    def check_target(self, folder: str) -> None:
        if folder not in self.folders:
            raise PolicyError(f"папка «{folder}» не разрешена. Разрешены: {', '.join(self.folders)}")

    def check_archive(self) -> None:
        if not self.allow_archive:
            raise PolicyError("архивация отключена в настройках")

    def in_scope(self, folder: str) -> bool:
        """Письмо можно трогать, только если оно лежит в одной из исходных папок (или их подпапках)."""
        return any(folder == s or folder.startswith(s + "|") for s in self.source_folders)

    def prompt_block(self) -> str:
        lines = [f"- {f} — {d}" if d else f"- {f}" for f, d in self.folders.items()]
        if self.allow_archive:
            lines.append(f"- (архив) — {self.archive_description}")
        return "\n".join(lines)
