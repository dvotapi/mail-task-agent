"""Выгрузка размеченных писем из triage_log и статистика согласия с агентом.

Полная выгрузка (с телом писем) — только локально, в data/dataset/ (в .gitignore).
Обезличенная — без тела: отправитель сводится к домену, в теме маскируются адреса, телефоны и номера.
Перед тем как класть обезличенную выгрузку в репозиторий, её всё равно нужно просмотреть глазами:
имена и названия организаций в теме автоматически не вычищаются.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from email.utils import parseaddr
from pathlib import Path

from .db import TaskStore

SERVICE_LOCALS = {"noreply", "no-reply", "donotreply", "do-not-reply", "orders", "order", "info", "news",
                  "newsletter", "billing", "support", "notifications", "notification", "mailer", "promo",
                  "alert", "alerts", "robot", "bot", "service", "shop", "receipts", "check"}
LABELED = ("agree", "correct")


def anonymize_sender(sender: str) -> str:
    """«Имя <ivan.petrov@corp.ru>» → «user@corp.ru»; служебные адреса магазинов и сервисов сохраняются."""
    _, addr = parseaddr(sender or "")
    if "@" not in addr:
        return "unknown"
    local, domain = addr.lower().split("@", 1)
    return f"{local if local in SERVICE_LOCALS else 'user'}@{domain}"


def mask_text(text: str) -> str:
    text = re.sub(r"[\w.+-]+@[\w-]+\.[\w.-]+", "[email]", text or "")
    text = re.sub(r"\+?\d[\d\s()\-]{8,}\d", "[phone]", text)
    return re.sub(r"\d{4,}", lambda m: "#" * len(m.group()), text)


def label_of(row: dict) -> dict | None:
    if row["decision"] not in LABELED:
        return None
    return {"action": row["human_action"] or "none", "folder": row["human_folder"]}


def rows_for_export(store: TaskStore, anonymize: bool) -> list[dict]:
    out = []
    for r in store.triage_rows():
        label = label_of(r)
        if not label:
            continue
        item = {
            "id": f"real-{r['id']}",
            "date": r["email_date"],
            "sender": anonymize_sender(r["sender"]) if anonymize else r["sender"],
            "subject": mask_text(r["subject"]) if anonymize else r["subject"],
            "has_attachments": bool(r["has_attachments"]),
            "label": label,
            "agent": {"action": r["agent_action"], "folder": r["agent_folder"], "version": r["version"]},
            "decision": r["decision"],
        }
        if not anonymize:
            item["message_id"] = r["message_id"]
            item["account_id"] = r["account_id"]
        out.append(item)
    return out


def export(store: TaskStore, path: Path, anonymize: bool, reader=None) -> int:
    """reader (клиент почты) — подтянуть текст писем; только для локальной выгрузки без обезличивания."""
    if anonymize and reader is not None:
        raise ValueError("текст писем в обезличенную выгрузку не кладём")
    rows = rows_for_export(store, anonymize)
    if reader is not None:
        for item in rows:
            try:
                item["body"] = reader.get_message(item["message_id"]).body
            except Exception as e:  # noqa: BLE001
                item["body_error"] = str(e)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for item in rows:
            f.write(json.dumps(item, ensure_ascii=False) + "\n")
    return len(rows)


def stats(store: TaskStore) -> dict:
    rows = store.triage_rows()
    decisions = Counter(r["decision"] for r in rows)
    judged = sum(decisions[d] for d in ("agree", "correct", "reject", "undone"))
    confusion = Counter()
    for r in rows:
        label = label_of(r)
        if label:
            agent = r["agent_folder"] or r["agent_action"]
            truth = label["folder"] or label["action"]
            confusion[(agent, truth)] += 1
    return {
        "total": len(rows),
        "decisions": dict(decisions),
        "agreement": round(decisions["agree"] / judged, 3) if judged else None,
        "labeled_for_dataset": sum(1 for r in rows if label_of(r)),
        "errors": [{"agent": a, "truth": t, "count": c} for (a, t), c in confusion.items() if a != t],
    }
