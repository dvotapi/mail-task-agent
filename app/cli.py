"""Командная строка с подтверждением каждого действия.

    python -m app.cli process data/emails/example.json
    python -m app.cli fetch --box GMAIL -n 5          # IMAP, только чтение; письма → data/inbox/
    python -m app.cli tasks
    python -m app.cli plan week
"""
from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

from .config import ROOT, Settings
from .llm import OpenAICompatClient
from .models import Email
from .planner import build_plan, render_plan
from .service import TaskService

KIND = {"create": "Новая задача", "update": "Изменить задачу", "complete": "Закрыть задачу"}


def describe(p: dict) -> str:
    parts = [KIND[p["kind"]]]
    if p.get("task_id"):
        parts.append(f"#{p['task_id']}")
    if p.get("title"):
        parts.append(f"«{p['title']}»")
    if "due_date" in p:
        parts.append(f"срок: {p['due_date'] or 'без срока'}" + (f" ({p['due_text']})" if p.get("due_text") else ""))
    parts.append(f"\n     основание: «{p.get('source_quote', '')}»")
    return " ".join(parts)


def confirm_all(service: TaskService, proposals: list[dict]) -> None:
    for p in proposals:
        print(f"\n  [{p['action_id']}] {describe(p)}")
        answer = input("  Применить? [y/N] ").strip().lower()
        if answer in {"y", "д", "да", "yes"}:
            service.store.approve(p["action_id"])
            print("  ✓ сохранено")
        else:
            service.store.reject(p["action_id"])
            print("  ✗ отклонено")


def handle(service: TaskService, email: Email) -> None:
    print(f"\n=== {email.subject or '(без темы)'} — {email.sender} — {email.date:%Y-%m-%d}")
    result = service.process(email)
    print(f"агент: {result.answer}")
    print(f"(шагов {len(result.steps)}, токенов {result.total_tokens}, {result.seconds} с, {result.version})")
    if result.proposals:
        confirm_all(service, result.proposals)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="python -m app.cli")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("process", help="обработать письмо из JSON-файла")
    p.add_argument("files", nargs="+")
    f = sub.add_parser("fetch", help="забрать последние письма по IMAP (только чтение)")
    f.add_argument("--box", required=True, help="GMAIL, YANDEX, HSE, INBOX, CORP")
    f.add_argument("-n", type=int, default=5)
    f.add_argument("--process", action="store_true", help="сразу передать агенту")
    t = sub.add_parser("tasks", help="список задач")
    t.add_argument("--status", default="open", choices=["open", "done", "all"])
    pl = sub.add_parser("plan", help="план на период")
    pl.add_argument("period", choices=["day", "week", "month"])
    pl.add_argument("--today", type=date.fromisoformat, default=date.today())
    args = ap.parse_args(argv)

    settings = Settings.from_env()
    service = TaskService(settings, OpenAICompatClient(settings))

    if args.cmd == "process":
        for path in args.files:
            handle(service, Email.from_file(path))
    elif args.cmd == "fetch":
        from .sources.imap import fetch_recent
        emails = fetch_recent(args.box.upper(), args.n)
        out = ROOT / "data" / "inbox"
        out.mkdir(parents=True, exist_ok=True)
        for e in emails:
            name = "".join(ch if ch.isalnum() else "_" for ch in e.id)[:80]
            (out / f"{name}.json").write_text(e.model_dump_json(by_alias=True, indent=2), encoding="utf-8")
            print(f"{e.date:%Y-%m-%d} {e.sender[:40]:40} {e.subject[:60]}")
            if args.process:
                handle(service, e)
        print(f"\nсохранено в {out.relative_to(ROOT)}: {len(emails)}")
    elif args.cmd == "tasks":
        rows = service.store.list_tasks(status=None if args.status == "all" else args.status)
        for r in rows:
            print(f"#{r['id']:<4} {r['status']:5} {r['due_date'] or 'без срока':10}  {r['title']}")
        if not rows:
            print("задач нет")
    elif args.cmd == "plan":
        print(render_plan(build_plan(service.store, args.period, args.today)))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception as e:  # noqa: BLE001
        print(f"ошибка: {e}", file=sys.stderr)
        sys.exit(1)
