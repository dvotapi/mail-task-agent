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
from .service import TaskService, policy_for

KIND = {"create": "Новая задача", "update": "Изменить задачу", "complete": "Закрыть задачу",
        "move": "Переложить письмо", "archive": "Письмо в архив"}
MAIL_KINDS = ("move", "archive")


def describe(p: dict) -> str:
    if p["kind"] in MAIL_KINDS:
        where = f" → {p['folder']}" if p.get("folder") else ""
        return f"{KIND[p['kind']]}{where}\n     причина: {p.get('reason', '')}"
    parts = [KIND[p["kind"]]]
    if p.get("task_id"):
        parts.append(f"#{p['task_id']}")
    if p.get("title"):
        parts.append(f"«{p['title']}»")
    if "due_date" in p:
        parts.append(f"срок: {p['due_date'] or 'без срока'}" + (f" ({p['due_text']})" if p.get("due_text") else ""))
    parts.append(f"\n     основание: «{p.get('source_quote', '')}»")
    return " ".join(parts)


def confirm_all(service: TaskService, proposals: list[dict], executor=None) -> None:
    for p in proposals:
        print(f"\n  [{p['action_id']}] {describe(p)}")
        is_mail = p["kind"] in MAIL_KINDS
        if is_mail and executor is None:
            print("  (действие с ящиком пропущено: письмо не из Fluxmail)")
            service.store.update_mail_action(p["action_id"], status="rejected", error="нет подключения к ящику")
            continue
        answer = input("  Применить? [y/N] ").strip().lower()
        yes = answer in {"y", "д", "да", "yes"}
        if is_mail:
            if yes:
                try:
                    executor.approve(p["action_id"])
                    print(f"  ✓ выполнено (отменить: python -m app.cli mail undo {p['action_id']})")
                except Exception as e:  # noqa: BLE001
                    print(f"  ✗ не выполнено: {e}")
            else:
                executor.reject(p["action_id"])
                print("  ✗ отклонено")
        elif yes:
            service.store.approve(p["action_id"])
            print("  ✓ сохранено")
        else:
            service.store.reject(p["action_id"])
            print("  ✗ отклонено")


def mail_clients(settings: Settings):
    """Два клиента Fluxmail: чтение (сборщик) и организация (исполнитель)."""
    from .mail.fluxmail import FluxmailClient
    reader = FluxmailClient(settings.fluxmail_api_url, settings.fluxmail_read_key, settings.fluxmail_account_id)
    organizer = FluxmailClient(settings.fluxmail_api_url, settings.fluxmail_organize_key,
                               settings.fluxmail_account_id)
    return reader, organizer


def handle(service: TaskService, email: Email, executor=None) -> None:
    print(f"\n=== {email.subject or '(без темы)'} — {email.sender} — {email.date:%Y-%m-%d}")
    result = service.process(email)
    print(f"агент: {result.answer}")
    print(f"(шагов {len(result.steps)}, токенов {result.total_tokens}, {result.seconds} с, {result.version})")
    if result.blocked:
        print(f"⚠ заблокированы попытки агента: {result.blocked}")
    if result.proposals:
        confirm_all(service, result.proposals, executor)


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
    m = sub.add_parser("mail", help="почта через Fluxmail: разбор, журнал действий, отмена")
    msub = m.add_subparsers(dest="mail_cmd", required=True)
    mf = msub.add_parser("triage", help="разобрать новые письма из исходной папки (config/folders.json)")
    mf.add_argument("--folder", default=None, help="по умолчанию — первая из source_folders")
    mf.add_argument("-n", type=int, default=5)
    mf.add_argument("--label", action="store_true",
                    help="режим разметки: спрашивать и тогда, когда агент оставил письмо на месте")
    ma = msub.add_parser("actions", help="журнал действий с ящиком")
    ma.add_argument("--status", default=None, choices=["pending", "done", "failed", "rejected", "undone"])
    mu = msub.add_parser("undo", help="вернуть письмо туда, где оно было")
    mu.add_argument("action_id", type=int)
    msub.add_parser("folders", help="папки ящика и что из них разрешено агенту")
    d = sub.add_parser("dataset", help="разметка писем: статистика и выгрузка")
    dsub = d.add_subparsers(dest="ds_cmd", required=True)
    dsub.add_parser("stats", help="сколько писем размечено и насколько часто вы согласны с агентом")
    de = dsub.add_parser("export", help="выгрузить размеченные письма в JSONL")
    de.add_argument("--anonymize", action="store_true", help="без тела писем, с маскировкой адресов и номеров")
    de.add_argument("--with-body", action="store_true", help="подтянуть текст писем (только локально)")
    de.add_argument("--out", default=None)
    c = sub.add_parser("costs", help="расход на модель по журналу запросов")
    c.add_argument("--days", type=int, default=30)
    args = ap.parse_args(argv)

    settings = Settings.from_env()
    service = TaskService(settings, OpenAICompatClient(settings), policy=policy_for(settings))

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
    elif args.cmd == "mail":
        run_mail(args, settings, service)
    elif args.cmd == "dataset":
        run_dataset(args, settings, service)
    elif args.cmd == "costs":
        from .costs import spend_from_log
        for days in sorted({1, 7, args.days}):
            sp = spend_from_log(settings.log_path, days)
            per = f"  ${sp['per_email_usd']:.5f} за письмо" if sp["per_email_usd"] is not None else ""
            unk = f"  (без цены: {sp['unknown_price']})" if sp["unknown_price"] else ""
            print(f"за {days:>3} дн.: ${sp['cost_usd']:.4f}  писем {sp['emails']:>4}  токенов {sp['tokens']:>8}{per}{unk}")
    elif args.cmd == "plan":
        print(render_plan(build_plan(service.store, args.period, args.today)))


def run_mail(args, settings: Settings, service: TaskService) -> None:
    from .mail.executor import MailExecutor
    from .mail.policy import MailPolicy
    policy = service.policy or MailPolicy.load(settings.mail_policy_path)
    reader, organizer = mail_clients(settings)
    executor = MailExecutor(service.store, organizer, policy)

    if args.mail_cmd == "folders":
        for f in reader.list_folders():
            mark = "→ можно класть" if f["id"] in policy.folders else (
                "← источник" if policy.in_scope(f["id"]) else "")
            print(f"{f['id']:45} {f.get('role', ''):8} {mark}")
    elif args.mail_cmd == "actions":
        for a in service.store.mail_actions(status=args.status):
            print(f"#{a['id']:<4} {a['status']:8} {a['kind']:7} {a['to_folder'] or '(архив)':35} "
                  f"{(a['subject'] or '')[:50]}  {a['error'] or ''}")
    elif args.mail_cmd == "undo":
        a = executor.undo(args.action_id)
        service.store.mark_undone(a["message_id"])
        print(f"✓ письмо возвращено в «{a['from_folder']}»")
    elif args.mail_cmd == "triage":
        if service.policy is None:
            raise SystemExit("для разбора ящика нужен PROMPT_VERSION=v4 в .env")
        folder = args.folder or policy.source_folders[0]
        if not policy.in_scope(folder):
            raise SystemExit(f"папка «{folder}» вне source_folders в {settings.mail_policy_path}")
        headers = reader.list_messages(folder, page_size=args.n)
        new = [h for h in headers if not service.store.is_processed(h.id, h.account_id)]
        print(f"в «{folder}»: {len(headers)} писем, новых для агента: {len(new)}")
        from .labeling import triage_one
        for h in new:
            msg = reader.get_message(h.id)
            triage_one(service, executor, policy, msg.to_email(), label_mode=args.label)
            service.store.mark_processed(msg.id, msg.account_id)


def run_dataset(args, settings: Settings, service: TaskService) -> None:
    import json as _json
    from .dataset import export, stats
    if args.ds_cmd == "stats":
        print(_json.dumps(stats(service.store), ensure_ascii=False, indent=2))
        return
    name = "triage_anon.jsonl" if args.anonymize else "triage.jsonl"
    out = Path(args.out) if args.out else ROOT / "data" / "dataset" / name
    reader = mail_clients(settings)[0] if args.with_body else None
    n = export(service.store, out, anonymize=args.anonymize, reader=reader)
    print(f"выгружено {n} размеченных писем → {out}")
    if args.anonymize:
        print("Перед коммитом просмотрите файл: имена и названия в темах автоматически не вычищаются.")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception as e:  # noqa: BLE001
        print(f"ошибка: {e}", file=sys.stderr)
        sys.exit(1)
