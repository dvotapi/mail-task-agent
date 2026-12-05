"""Локальное хранилище задач (SQLite).

tasks            — сохранённые задачи;
pending_actions  — предложения агента, ждущие подтверждения человеком (human-in-the-loop).
Агент пишет только в pending_actions; в tasks изменения попадают через approve().
"""
from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    due_date TEXT,                 -- ISO-дата или NULL, если срока нет
    due_text TEXT,                 -- фраза о сроке из письма
    source_quote TEXT,             -- фрагмент письма-основания
    email_id TEXT,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'done')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pending_actions (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('create', 'update', 'complete')),
    task_id INTEGER,
    payload TEXT NOT NULL,         -- JSON с полями задачи
    email_id TEXT,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected')),
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS processed_emails (
    message_id TEXT NOT NULL,
    account_id TEXT NOT NULL DEFAULT '',
    request_id TEXT,
    processed_at TEXT NOT NULL,
    PRIMARY KEY (message_id, account_id)
);
CREATE TABLE IF NOT EXISTS triage_log (
    id INTEGER PRIMARY KEY,
    message_id TEXT NOT NULL,
    account_id TEXT NOT NULL DEFAULT '',
    sender TEXT,
    subject TEXT,
    email_date TEXT,
    has_attachments INTEGER NOT NULL DEFAULT 0,
    source_folder TEXT,
    agent_action TEXT NOT NULL,     -- move / archive / none
    agent_folder TEXT,
    agent_reason TEXT,
    tasks_proposed INTEGER NOT NULL DEFAULT 0,
    version TEXT,
    request_id TEXT,
    human_action TEXT,              -- правильный ответ по мнению человека; NULL — не размечено
    human_folder TEXT,
    decision TEXT NOT NULL DEFAULT 'unlabeled'
        CHECK (decision IN ('unlabeled', 'agree', 'reject', 'correct', 'undone')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS mail_actions (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('move', 'archive')),
    account_id TEXT,
    message_id TEXT NOT NULL,      -- ID письма у провайдера
    subject TEXT,
    to_folder TEXT,                -- куда (для archive — NULL, папку определяет провайдер)
    from_folder TEXT,              -- откуда: заполняется при выполнении, нужно для отмены
    reason TEXT,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'rejected', 'done', 'failed', 'undone')),
    error TEXT,
    created_at TEXT NOT NULL,
    executed_at TEXT
);
"""

TASK_FIELDS = ("title", "due_date", "due_text", "source_quote")


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class TaskStore:
    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    # ---------- чтение ----------
    def get_task(self, task_id: int) -> dict | None:
        row = self.conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return dict(row) if row else None

    def list_tasks(self, status: str | None = "open", due_from: str | None = None,
                   due_to: str | None = None, include_undated: bool = True) -> list[dict]:
        sql, args = "SELECT * FROM tasks WHERE 1=1", []
        if status:
            sql += " AND status = ?"
            args.append(status)
        if due_from or due_to:
            cond = "due_date BETWEEN ? AND ?"
            args += [due_from or "0000-01-01", due_to or "9999-12-31"]
            sql += f" AND ({cond}{' OR due_date IS NULL' if include_undated else ''})"
        sql += " ORDER BY due_date IS NULL, due_date, id"
        return [dict(r) for r in self.conn.execute(sql, args)]

    def find_similar(self, query: str, limit: int = 5) -> list[dict]:
        """Открытые задачи, похожие по словам на запрос (простое пересечение основ слов)."""
        def stems(s: str) -> set[str]:
            import re
            words = re.findall(r"\w+", (s or "").lower().replace("ё", "е"))
            return {w[:5] for w in words if len(w) > 3}
        q = stems(query)
        scored = []
        for t in self.list_tasks(status="open"):
            score = len(q & stems(f"{t['title']} {t['source_quote']}"))
            if score:
                scored.append((score, t))
        scored.sort(key=lambda x: -x[0])
        return [t for _, t in scored[:limit]]

    def pending(self, email_id: str | None = None) -> list[dict]:
        sql, args = "SELECT * FROM pending_actions WHERE status = 'pending'", []
        if email_id:
            sql += " AND email_id = ?"
            args.append(email_id)
        rows = [dict(r) for r in self.conn.execute(sql + " ORDER BY id", args)]
        for r in rows:
            r["payload"] = json.loads(r["payload"])
        return rows

    # ---------- предложения агента ----------
    def propose(self, kind: str, payload: dict, task_id: int | None = None, email_id: str | None = None) -> int:
        cur = self.conn.execute(
            "INSERT INTO pending_actions (kind, task_id, payload, email_id, created_at) VALUES (?, ?, ?, ?, ?)",
            (kind, task_id, json.dumps(payload, ensure_ascii=False), email_id, _now()),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    # ---------- решения человека ----------
    def approve(self, action_id: int) -> dict:
        row = self.conn.execute("SELECT * FROM pending_actions WHERE id = ?", (action_id,)).fetchone()
        if not row:
            raise KeyError(f"нет предложения {action_id}")
        if row["status"] != "pending":
            raise ValueError(f"предложение {action_id} уже {row['status']}")
        payload = json.loads(row["payload"])
        now = _now()
        if row["kind"] == "create":
            cur = self.conn.execute(
                "INSERT INTO tasks (title, due_date, due_text, source_quote, email_id, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (payload["title"], payload.get("due_date"), payload.get("due_text"),
                 payload.get("source_quote"), row["email_id"], now, now),
            )
            task_id = int(cur.lastrowid)
        elif row["kind"] == "update":
            task_id = row["task_id"]
            fields = {k: v for k, v in payload.items() if k in ("title", "due_date", "due_text")}
            if fields:
                sets = ", ".join(f"{k} = ?" for k in fields)
                self.conn.execute(f"UPDATE tasks SET {sets}, updated_at = ? WHERE id = ?",
                                  (*fields.values(), now, task_id))
        else:  # complete
            task_id = row["task_id"]
            self.conn.execute("UPDATE tasks SET status = 'done', updated_at = ? WHERE id = ?", (now, task_id))
        self.conn.execute("UPDATE pending_actions SET status = 'approved' WHERE id = ?", (action_id,))
        self.conn.commit()
        return self.get_task(task_id) or {}

    def reject(self, action_id: int) -> None:
        cur = self.conn.execute(
            "UPDATE pending_actions SET status = 'rejected' WHERE id = ? AND status = 'pending'", (action_id,))
        self.conn.commit()
        if cur.rowcount == 0:
            raise KeyError(f"нет ожидающего предложения {action_id}")

    # ---------- какие письма уже разобраны ----------
    def is_processed(self, message_id: str, account_id: str = "") -> bool:
        return self.conn.execute("SELECT 1 FROM processed_emails WHERE message_id = ? AND account_id = ?",
                                 (message_id, account_id)).fetchone() is not None

    def mark_processed(self, message_id: str, account_id: str = "", request_id: str | None = None) -> None:
        self.conn.execute("INSERT OR REPLACE INTO processed_emails VALUES (?, ?, ?, ?)",
                          (message_id, account_id, request_id, _now()))
        self.conn.commit()

    # ---------- журнал разметки: решение агента и решение человека ----------
    def log_triage(self, *, message_id: str, account_id: str, sender: str, subject: str, email_date: str,
                   has_attachments: bool, source_folder: str, agent_action: str, agent_folder: str | None,
                   agent_reason: str, tasks_proposed: int, version: str, request_id: str) -> int:
        now = _now()
        cur = self.conn.execute(
            "INSERT INTO triage_log (message_id, account_id, sender, subject, email_date, has_attachments, "
            "source_folder, agent_action, agent_folder, agent_reason, tasks_proposed, version, request_id, "
            "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (message_id, account_id, sender, subject, email_date, int(has_attachments), source_folder,
             agent_action, agent_folder, agent_reason, tasks_proposed, version, request_id, now, now),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def label_triage(self, log_id: int, decision: str, human_action: str | None = None,
                     human_folder: str | None = None) -> None:
        self.conn.execute(
            "UPDATE triage_log SET decision = ?, human_action = ?, human_folder = ?, updated_at = ? WHERE id = ?",
            (decision, human_action, human_folder, _now(), log_id))
        self.conn.commit()

    def mark_undone(self, message_id: str) -> None:
        """Отмена действия — сигнал, что агент ошибся (правильный ответ неизвестен)."""
        row = self.conn.execute("SELECT id FROM triage_log WHERE message_id = ? ORDER BY id DESC LIMIT 1",
                                (message_id,)).fetchone()
        if row:
            self.label_triage(row["id"], "undone")

    def triage_rows(self, decision: str | None = None) -> list[dict]:
        sql, args = "SELECT * FROM triage_log", []
        if decision:
            sql += " WHERE decision = ?"
            args.append(decision)
        return [dict(r) for r in self.conn.execute(sql + " ORDER BY id", args)]

    # ---------- действия с почтовым ящиком ----------
    def propose_mail(self, kind: str, account_id: str | None, message_id: str, subject: str,
                     to_folder: str | None, reason: str) -> int:
        cur = self.conn.execute(
            "INSERT INTO mail_actions (kind, account_id, message_id, subject, to_folder, reason, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (kind, account_id, message_id, subject, to_folder, reason, _now()),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def get_mail_action(self, action_id: int) -> dict | None:
        row = self.conn.execute("SELECT * FROM mail_actions WHERE id = ?", (action_id,)).fetchone()
        return dict(row) if row else None

    def mail_actions(self, status: str | None = "pending") -> list[dict]:
        sql, args = "SELECT * FROM mail_actions", []
        if status:
            sql += " WHERE status = ?"
            args.append(status)
        return [dict(r) for r in self.conn.execute(sql + " ORDER BY id", args)]

    def update_mail_action(self, action_id: int, **fields: Any) -> None:
        allowed = {"status", "from_folder", "error", "executed_at"}
        fields = {k: v for k, v in fields.items() if k in allowed}
        sets = ", ".join(f"{k} = ?" for k in fields)
        self.conn.execute(f"UPDATE mail_actions SET {sets} WHERE id = ?", (*fields.values(), action_id))
        self.conn.commit()

    # ---------- для eval и тестов ----------
    def seed(self, tasks: list[dict[str, Any]]) -> None:
        now = _now()
        for t in tasks:
            self.conn.execute(
                "INSERT INTO tasks (id, title, due_date, due_text, source_quote, email_id, status, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (t.get("id"), t["title"], t.get("due_date"), t.get("due_text"), t.get("source_quote"),
                 t.get("email_id"), t.get("status", "open"), now, now),
            )
        self.conn.commit()


def period_bounds(period: str, today: date) -> tuple[date, date]:
    if period == "day":
        return today, today
    if period == "week":
        start = today - timedelta(days=today.weekday())
        return start, start + timedelta(days=6)
    if period == "month":
        nxt = (today.replace(day=28) + timedelta(days=4)).replace(day=1)
        return today.replace(day=1), nxt - timedelta(days=1)
    raise ValueError("period должен быть day, week или month")
