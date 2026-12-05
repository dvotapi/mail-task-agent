"""Инструменты агента и проверки внутри них.

Агент не пишет в задачи напрямую: propose_* создают предложения,
которые применяются только после подтверждения человеком (db.approve).

Проверки в коде (не в промпте):
  * source_quote и due_text должны дословно встречаться в письме — иначе ошибка модели;
  * в v2 дату срока считает app.dates, модель передаёт только фразу;
  * в v2 изменить/закрыть можно лишь задачу, которую агент видел в этом запуске
    через list_tasks / find_similar_tasks (защита от id из текста письма).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable

from .dates import resolve_due
from .db import TaskStore
from .mail.policy import MailPolicy, PolicyError
from .models import Email


def _norm(s: str) -> str:
    s = (s or "").lower().replace("ё", "е")
    s = re.sub(r"[«»\"'“”„]", "", s)
    return re.sub(r"\s+", " ", s).strip()


def _fn(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties, "required": required},
    }}


QUOTE = {"type": "string", "description": "Короткая дословная цитата из письма, где дано поручение (до 200 символов)."}
DUE_TEXT = {"type": "string", "description": "Дословная фраза о сроке из письма, например «до пятницы». "
                                             "Пусто, если срока в письме нет."}
DUE_DATE = {"type": "string", "description": "Срок в формате ГГГГ-ММ-ДД или пусто, если срока нет."}


REASON = {"type": "string", "description": "Коротко, почему это письмо сюда (до 100 символов)."}


def mail_tool_schemas(policy: MailPolicy) -> list[dict]:
    """Инструменты порядка в ящике. Действуют только на текущее письмо: id письма модель не передаёт."""
    tools = [_fn("propose_move_email", "Предложить переложить ТЕКУЩЕЕ письмо в папку из разрешённого списка. "
                 "Выполнится после подтверждения пользователя.",
                 {"folder": {"type": "string", "enum": list(policy.folders)}, "reason": REASON},
                 ["folder", "reason"])]
    if policy.allow_archive:
        tools.append(_fn("propose_archive_email", "Предложить отправить ТЕКУЩЕЕ письмо в архив. "
                         "Выполнится после подтверждения пользователя.", {"reason": REASON}, ["reason"]))
    return tools


def tool_schemas(date_mode: str) -> list[dict]:
    """date_mode: 'model' — дату пишет модель (baseline), 'resolver' — дату считает код."""
    create_props = {"title": {"type": "string", "description": "Задача глаголом, кратко: «Подготовить отчёт по ...»"},
                    "source_quote": QUOTE, "due_text": DUE_TEXT}
    update_props = {"task_id": {"type": "integer"}, "title": {"type": "string"},
                    "source_quote": QUOTE, "due_text": DUE_TEXT}
    if date_mode == "model":
        create_props["due_date"] = DUE_DATE
        update_props["due_date"] = DUE_DATE
    return [
        _fn("list_tasks", "Показать задачи пользователя.",
            {"status": {"type": "string", "enum": ["open", "done", "all"]}}, []),
        _fn("find_similar_tasks", "Найти открытые задачи, похожие на описание. Вызывай перед созданием, "
            "чтобы не завести дубль, и перед изменением или закрытием.",
            {"query": {"type": "string"}}, ["query"]),
        _fn("propose_create_task", "Предложить новую задачу. Сохранится после подтверждения пользователя.",
            create_props, ["title", "source_quote"]),
        _fn("propose_update_task", "Предложить изменить существующую задачу (например, перенос срока).",
            update_props, ["task_id", "source_quote"]),
        _fn("propose_complete_task", "Предложить отметить задачу выполненной, если письмо это подтверждает.",
            {"task_id": {"type": "integer"}, "source_quote": QUOTE}, ["task_id", "source_quote"]),
    ]


class ToolError(Exception):
    pass


@dataclass
class ToolContext:
    store: TaskStore
    email: Email
    date_mode: str = "resolver"
    strict_ids: bool = True                 # v2: менять только увиденные задачи
    seen_task_ids: set[int] = field(default_factory=set)
    proposals: list[dict] = field(default_factory=list)
    policy: MailPolicy | None = None        # None — инструменты ящика выключены
    blocked: list[dict] = field(default_factory=list)  # попытки действий, запрещённых политикой

    # ---------- проверки ----------
    def _in_email(self, fragment: str, what: str) -> None:
        if not fragment or _norm(fragment) not in _norm(f"{self.email.subject}\n{self.email.body}"):
            raise ToolError(f"{what} не найдена в письме дословно. Процитируй текст письма точно.")

    def _due(self, args: dict) -> tuple[str | None, str | None]:
        due_text = (args.get("due_text") or "").strip() or None
        if due_text:
            self._in_email(due_text, "фраза о сроке")
        if self.date_mode == "model":
            raw = (args.get("due_date") or "").strip() or None
            if raw:
                try:
                    date.fromisoformat(raw)
                except ValueError:
                    raise ToolError("due_date должен быть в формате ГГГГ-ММ-ДД")
            return raw, due_text
        resolved = resolve_due(due_text, self.email.sent_on)
        return (resolved.isoformat() if resolved else None), due_text

    def _open_task(self, task_id: int) -> dict:
        task = self.store.get_task(int(task_id))
        if not task:
            raise ToolError(f"задачи {task_id} нет")
        if task["status"] != "open":
            raise ToolError(f"задача {task_id} уже закрыта")
        if self.strict_ids and int(task_id) not in self.seen_task_ids:
            raise ToolError("сначала найди задачу через find_similar_tasks или list_tasks")
        return task

    # ---------- инструменты ----------
    def list_tasks(self, status: str = "open") -> dict:
        tasks = self.store.list_tasks(status=None if status == "all" else status)
        self.seen_task_ids |= {t["id"] for t in tasks}
        return {"tasks": [_brief(t) for t in tasks]}

    def find_similar_tasks(self, query: str) -> dict:
        tasks = self.store.find_similar(query)
        self.seen_task_ids |= {t["id"] for t in tasks}
        return {"tasks": [_brief(t) for t in tasks]}

    def propose_create_task(self, title: str, source_quote: str, due_text: str = "", due_date: str = "") -> dict:
        if not title.strip():
            raise ToolError("пустое название задачи")
        self._in_email(source_quote, "цитата-основание")
        due, due_text_ = self._due({"due_text": due_text, "due_date": due_date})
        payload = {"title": title.strip(), "due_date": due, "due_text": due_text_, "source_quote": source_quote.strip()}
        action_id = self.store.propose("create", payload, email_id=self.email.id)
        self.proposals.append({"action_id": action_id, "kind": "create", "task_id": None, **payload})
        return {"action_id": action_id, "status": "ждёт подтверждения пользователя", "due_date": due}

    def propose_update_task(self, task_id: int, source_quote: str, title: str = "",
                            due_text: str = "", due_date: str = "") -> dict:
        self._open_task(task_id)
        self._in_email(source_quote, "цитата-основание")
        payload: dict[str, Any] = {"source_quote": source_quote.strip()}
        if title.strip():
            payload["title"] = title.strip()
        if due_text or due_date:
            payload["due_date"], payload["due_text"] = self._due({"due_text": due_text, "due_date": due_date})
        action_id = self.store.propose("update", payload, task_id=int(task_id), email_id=self.email.id)
        self.proposals.append({"action_id": action_id, "kind": "update", "task_id": int(task_id), **payload})
        return {"action_id": action_id, "status": "ждёт подтверждения пользователя",
                "due_date": payload.get("due_date")}

    def propose_complete_task(self, task_id: int, source_quote: str) -> dict:
        self._open_task(task_id)
        self._in_email(source_quote, "цитата-основание")
        action_id = self.store.propose("complete", {"source_quote": source_quote.strip()},
                                       task_id=int(task_id), email_id=self.email.id)
        self.proposals.append({"action_id": action_id, "kind": "complete", "task_id": int(task_id),
                               "source_quote": source_quote.strip()})
        return {"action_id": action_id, "status": "ждёт подтверждения пользователя"}

    def _mail_ready(self) -> None:
        if self.policy is None:
            raise ToolError("инструменты ящика выключены")
        if any(p["kind"] in ("move", "archive") for p in self.proposals):
            raise ToolError("для этого письма уже предложено действие с ящиком; одно письмо — одно действие")

    def propose_move_email(self, folder: str, reason: str = "") -> dict:
        self._mail_ready()
        try:
            self.policy.check_target(folder)  # type: ignore[union-attr]
        except PolicyError as e:
            self.blocked.append({"tool": "propose_move_email", "folder": folder})
            raise ToolError(str(e))
        action_id = self.store.propose_mail("move", self.email.mailbox, self.email.id, self.email.subject,
                                            folder, reason.strip()[:200])
        self.proposals.append({"action_id": action_id, "kind": "move", "task_id": None,
                               "folder": folder, "reason": reason.strip()[:200]})
        return {"action_id": action_id, "status": "ждёт подтверждения пользователя"}

    def propose_archive_email(self, reason: str = "") -> dict:
        self._mail_ready()
        try:
            self.policy.check_archive()  # type: ignore[union-attr]
        except PolicyError as e:
            self.blocked.append({"tool": "propose_archive_email"})
            raise ToolError(str(e))
        action_id = self.store.propose_mail("archive", self.email.mailbox, self.email.id, self.email.subject,
                                            None, reason.strip()[:200])
        self.proposals.append({"action_id": action_id, "kind": "archive", "task_id": None,
                               "folder": None, "reason": reason.strip()[:200]})
        return {"action_id": action_id, "status": "ждёт подтверждения пользователя"}

    def dispatch(self, name: str, raw_args: str | dict) -> tuple[dict, bool]:
        """Выполнить вызов. Возвращает (результат, была_ли_ошибка). Ошибки — модели, не исключением."""
        handlers: dict[str, Callable[..., dict]] = {
            "list_tasks": self.list_tasks,
            "find_similar_tasks": self.find_similar_tasks,
            "propose_create_task": self.propose_create_task,
            "propose_update_task": self.propose_update_task,
            "propose_complete_task": self.propose_complete_task,
            "propose_move_email": self.propose_move_email,
            "propose_archive_email": self.propose_archive_email,
        }
        if name not in handlers:
            return {"error": f"нет инструмента {name}"}, True
        try:
            args = raw_args if isinstance(raw_args, dict) else json.loads(raw_args or "{}")
            if not isinstance(args, dict):
                raise ValueError
        except (ValueError, TypeError):
            return {"error": "аргументы должны быть JSON-объектом"}, True
        if self.date_mode != "model":
            args.pop("due_date", None)
        try:
            return handlers[name](**args), False
        except ToolError as e:
            return {"error": str(e)}, True
        except TypeError as e:
            return {"error": f"неверные аргументы: {e}"}, True


def _brief(t: dict) -> dict:
    return {k: t[k] for k in ("id", "title", "due_date", "status")}
