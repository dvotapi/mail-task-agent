"""Разбор письма с разметкой: решение агента, решение человека и правильный ответ.

Каждое «да», «нет» и исправление сохраняется в triage_log. Это данные для двух проектов:
eval агента на реальной почте и набор «письмо → папка» для классификатора.

Логика разделена на функции без ввода с клавиатуры (их зовут и CLI, и Telegram-бот)
и интерактивную обёртку triage_one для командной строки.
"""
from __future__ import annotations

from typing import Callable

from .agent import AgentResult
from .mail.executor import ExecutionError, MailExecutor
from .mail.policy import MailPolicy
from .models import Email
from .service import TaskService

YES = {"y", "д", "да", "yes"}
MAIL_KINDS = ("move", "archive")


# ---------- функции без интерфейса ----------
def split_proposals(result: AgentResult) -> tuple[dict | None, list[dict]]:
    mail = next((p for p in result.proposals if p["kind"] in MAIL_KINDS), None)
    return mail, [p for p in result.proposals if p["kind"] not in MAIL_KINDS]


def record_triage(service: TaskService, email: Email, result: AgentResult) -> int:
    mail, tasks = split_proposals(result)
    return service.store.log_triage(
        message_id=email.id, account_id=email.mailbox or "", sender=email.sender, subject=email.subject,
        email_date=email.date.isoformat(), has_attachments=bool(email.attachments),
        source_folder=email.folder or "", agent_action=mail["kind"] if mail else "none",
        agent_folder=mail.get("folder") if mail else None, agent_reason=mail.get("reason", "") if mail else "",
        tasks_proposed=len(tasks), version=result.version, request_id=result.request_id)


def accept_agent_mail(service: TaskService, executor: MailExecutor, log_id: int, action_id: int) -> dict:
    """Человек согласен с действием агента: выполнить и отметить «agree». Ошибка — ExecutionError."""
    action = executor.approve(action_id)
    service.store.label_triage(log_id, "agree", action["kind"], action["to_folder"])
    return action


def reject_agent_mail(service: TaskService, executor: MailExecutor, log_id: int, action_id: int) -> None:
    """Человек не согласен, правильный ответ пока неизвестен."""
    executor.reject(action_id)
    service.store.label_triage(log_id, "reject")


def correct(service: TaskService, executor: MailExecutor, log_id: int, action: str, folder: str | None,
            execute: bool) -> dict | None:
    """Правильный ответ от человека. Если execute — сразу выполнить его. Возвращает выполненное действие."""
    row = next(r for r in service.store.triage_rows() if r["id"] == log_id)
    same = action == row["agent_action"] and folder == row["agent_folder"]
    service.store.label_triage(log_id, "agree" if same else "correct", action, folder)
    if action == "none" or not execute:
        return None
    aid = service.store.propose_mail(action, row["account_id"], row["message_id"], row["subject"], folder,
                                     "решение человека")
    return executor.approve(aid)


def options(policy: MailPolicy) -> list[tuple[str, str, str | None, str]]:
    """Варианты правильного ответа: (ключ, действие, папка, подпись)."""
    opts = [("0", "none", None, "оставить на месте")]
    opts += [(str(i), "move", f, f) for i, f in enumerate(policy.folders, start=1)]
    if policy.allow_archive:
        opts.append(("a", "archive", None, "в архив"))
    return opts


def option_by_key(policy: MailPolicy, key: str) -> tuple[str, str | None] | None:
    for k, action, folder, _ in options(policy):
        if k == key:
            return action, folder
    return None


# ---------- командная строка ----------
def ask_correct(policy: MailPolicy, ask: Callable[[str], str], say: Callable[[str], None],
                prompt: str) -> tuple[str, str | None] | None:
    say("     " + "   ".join(f"{k} — {label}" for k, _, _, label in options(policy)))
    answer = ask(prompt).strip().lower()
    if not answer:
        return None
    choice = option_by_key(policy, answer)
    if choice is None:
        say("     не понял ответ — пропускаю разметку")
    return choice


def triage_one(service: TaskService, executor: MailExecutor, policy: MailPolicy, email: Email,
               label_mode: bool = False, ask: Callable[[str], str] = input,
               say: Callable[[str], None] = print) -> int:
    """Разобрать одно письмо: агент → подтверждение задач → решение по ящику → запись в журнал."""
    from .cli import describe  # локальный импорт: cli импортирует этот модуль

    say(f"\n=== {email.subject or '(без темы)'} — {email.sender} — {email.date:%Y-%m-%d}")
    result = service.process(email)
    say(f"агент: {result.answer}")
    say(f"(шагов {len(result.steps)}, токенов {result.total_tokens}, {result.seconds} с, {result.version})")
    if result.blocked:
        say(f"⚠ заблокированы попытки агента: {result.blocked}")
    mail_prop, task_props = split_proposals(result)
    log_id = record_triage(service, email, result)

    for p in task_props:
        say(f"\n  [{p['action_id']}] {describe(p)}")
        if ask("  Применить? [y/N] ").strip().lower() in YES:
            service.store.approve(p["action_id"])
            say("  ✓ сохранено")
        else:
            service.store.reject(p["action_id"])
            say("  ✗ отклонено")

    def run_correction(choice: tuple[str, str | None]) -> None:
        action, folder = choice
        execute = action != "none" and ask("     Выполнить это сейчас? [y/N] ").strip().lower() in YES
        try:
            done = correct(service, executor, log_id, action, folder, execute)
            if done:
                say(f"     ✓ выполнено (отменить: python -m app.cli mail undo {done['id']})")
        except ExecutionError as e:
            say(f"     ✗ не выполнено: {e}")

    if mail_prop:
        say(f"\n  [{mail_prop['action_id']}] {describe(mail_prop)}")
        if ask("  Применить? [y/N] ").strip().lower() in YES:
            try:
                accept_agent_mail(service, executor, log_id, mail_prop["action_id"])
                say(f"  ✓ выполнено (отменить: python -m app.cli mail undo {mail_prop['action_id']})")
            except ExecutionError as e:
                say(f"  ✗ не выполнено: {e}")
            return log_id
        reject_agent_mail(service, executor, log_id, mail_prop["action_id"])
        say("  ✗ отклонено")
        choice = ask_correct(policy, ask, say, "  Куда правильно? (номер, Enter — пропустить) ")
        if choice:
            run_correction(choice)
        return log_id

    if label_mode:
        say("\n  Агент оставил письмо на месте.")
        choice = ask_correct(policy, ask, say, "  Верно? (Enter — да, или номер папки) ")
        if choice is None:
            service.store.label_triage(log_id, "agree", "none", None)
        else:
            run_correction(choice)
    return log_id
