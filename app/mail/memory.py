"""Почтовый ящик в памяти — для тестов, eval и демо без настоящей почты."""
from __future__ import annotations

from .base import MailError, MailMessage, ModifyResult


class InMemoryMailbox:
    def __init__(self, folders: list[str], messages: list[MailMessage] | None = None,
                 archive_folder: str = "Архив", account_id: str = "acct_memory"):
        self.account_id = account_id
        self.archive_folder = archive_folder
        self.folders = list(dict.fromkeys([*folders, archive_folder]))
        self.messages = {m.id: m for m in messages or []}
        self.log: list[tuple[str, str, str]] = []      # (действие, id, папка) — для проверок

    def list_folders(self) -> list[dict]:
        return [{"id": f, "name": f, **({"role": "archive"} if f == self.archive_folder else {})}
                for f in self.folders]

    def list_messages(self, folder: str, page_size: int = 20, after: str | None = None) -> list[MailMessage]:
        rows = [m for m in self.messages.values() if m.folder == folder
                and (not after or m.date.date().isoformat() >= after)]
        return sorted(rows, key=lambda m: m.date, reverse=True)[:page_size]

    def get_message(self, message_id: str) -> MailMessage:
        if message_id not in self.messages:
            raise MailError(f"нет письма {message_id}", "not_found")
        return self.messages[message_id]

    def _put(self, action: str, message_ids: list[str], folder: str) -> ModifyResult:
        if folder not in self.folders:
            raise MailError(f"нет папки {folder}", "folder_not_found")
        ok, failed = [], []
        for i in message_ids:
            if i in self.messages:
                self.messages[i].folder = folder
                self.log.append((action, i, folder))
                ok.append(i)
            else:
                failed.append({"messageId": i, "code": "not_found"})
        return ModifyResult(ok, failed, [])

    def move(self, message_ids: list[str], folder: str) -> ModifyResult:
        return self._put("move", message_ids, folder)

    def archive(self, message_ids: list[str]) -> ModifyResult:
        return self._put("archive", message_ids, self.archive_folder)
