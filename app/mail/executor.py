"""Исполнитель действий с ящиком. Вызывается только после подтверждения человеком.

Перед действием ещё раз проверяет политику: папка назначения разрешена, письмо лежит
в разрешённой исходной папке. Запоминает исходную папку, чтобы действие можно было отменить.
"""
from __future__ import annotations

from datetime import datetime

from ..db import TaskStore
from .base import MailClient, MailError
from .policy import MailPolicy, PolicyError


class ExecutionError(RuntimeError):
    pass


class MailExecutor:
    def __init__(self, store: TaskStore, client: MailClient, policy: MailPolicy):
        self.store, self.client, self.policy = store, client, policy

    def _get(self, action_id: int, status: str) -> dict:
        a = self.store.get_mail_action(action_id)
        if not a:
            raise KeyError(f"нет действия {action_id}")
        if a["status"] != status:
            raise ValueError(f"действие {action_id} в статусе {a['status']}, ожидался {status}")
        return a

    def approve(self, action_id: int) -> dict:
        a = self._get(action_id, "pending")
        try:
            msg = self.client.get_message(a["message_id"])
            source = msg.folder                      # запоминаем до действия — нужно для отмены
            if not self.policy.in_scope(source):
                raise PolicyError(f"письмо лежит в «{source}», вне разрешённых исходных папок")
            if a["kind"] == "move":
                self.policy.check_target(a["to_folder"])
                if source == a["to_folder"]:
                    raise PolicyError("письмо уже в этой папке")
                res = self.client.move([a["message_id"]], a["to_folder"])
            else:
                self.policy.check_archive()
                res = self.client.archive([a["message_id"]])
            if not res.ok:
                raise MailError(f"провайдер не подтвердил действие: failed={res.failed} uncertain={res.uncertain}",
                                "not_confirmed")
        except (PolicyError, MailError) as e:
            self.store.update_mail_action(action_id, status="failed", error=str(e),
                                          executed_at=datetime.now().isoformat(timespec="seconds"))
            raise ExecutionError(str(e)) from e
        self.store.update_mail_action(action_id, status="done", from_folder=source,
                                      executed_at=datetime.now().isoformat(timespec="seconds"))
        return self.store.get_mail_action(action_id) or {}

    def reject(self, action_id: int) -> None:
        self._get(action_id, "pending")
        self.store.update_mail_action(action_id, status="rejected")

    def undo(self, action_id: int) -> dict:
        """Вернуть письмо в папку, где оно было до действия."""
        a = self._get(action_id, "done")
        if not a["from_folder"]:
            raise ExecutionError("неизвестна исходная папка")
        res = self.client.move([a["message_id"]], a["from_folder"])
        if not res.ok:
            raise ExecutionError(f"не удалось вернуть письмо: {res.failed or res.uncertain}")
        self.store.update_mail_action(action_id, status="undone")
        return self.store.get_mail_action(action_id) or {}
