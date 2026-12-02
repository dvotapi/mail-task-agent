"""Общий слой для API и CLI: обработать письмо, применить решение, построить план.
Журнал запросов пишется без текста писем (только метаданные)."""
from __future__ import annotations

import json
import time
from pathlib import Path

from .agent import AgentResult, run_agent
from .config import Settings
from .db import TaskStore
from .llm import LLMClient
from .models import Email


class TaskService:
    def __init__(self, settings: Settings, client: LLMClient, store: TaskStore | None = None):
        self.settings = settings
        self.client = client
        self.store = store or TaskStore(settings.db_path)

    def process(self, email: Email) -> AgentResult:
        result = run_agent(email, self.store, self.client, self.settings)
        self.log({"event": "process", "request_id": result.request_id, "email_id": email.id,
                  "mailbox": email.mailbox, "version": result.version,
                  "status": "error" if result.error else ("limit" if result.stopped_by_limit else "ok"),
                  "proposals": len(result.proposals), "tool_errors": result.tool_errors,
                  "tokens": result.total_tokens, "seconds": result.seconds, "email_chars": len(email.body)})
        return result

    def log(self, record: dict) -> None:
        if not self.settings.log_path:
            return
        path = Path(self.settings.log_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        record = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), **record}
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
