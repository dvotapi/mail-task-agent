"""Разбор письма с разметкой: решение агента, решение человека и правильный ответ.

Каждое «да», «нет» и исправление сохраняется в triage_log. Это данные для двух проектов:
eval агента на реальной почте и обучающий/проверочный набор классификатора писем.
Функции принимают ask/say, чтобы их можно было проверять в тестах без клавиатуры.
"""
from __future__ import annotations

from typing import Callable

from .mail.executor import ExecutionError, MailExecutor
from .mail.policy import MailPolicy
from .models import Email
from .service import TaskService

YES = {"y", "д", "да", "yes"}
MAIL_KINDS = ("move", "archive")


def _options(policy: MailPolicy) -> list[tuple[str, str | None, str]]:
    """Варианты правильного ответа: (ключ, действие/папка, подпись)."""
    opts = [("0", None, "оставить на месте")]
    opts += [(str(i), f, f) for i, f in enumerate(policy.folders, start=1)]
    if policy.allow_archive:
        opts.append(("a", "__archive__", "в архив"))
    return opts


def ask_correct(policy: MailPolicy, ask: Callable[[str], str], say: Callable[[str], None],
                prompt: str) -> tuple[str, str | None] | None:
    """Спросить правильный ответ. Возвращает (action, folder) или None, если человек пропустил."""
    opts = _options(policy)
    say("     " + "   ".join(f"{k} — {label}" for k, _, label in opts))
    answer = ask(prompt).strip().lower()
    if not answer:
        return None
    for key, value, _ in opts:
        if answer == key:
            if value is None:
                return ("none", None)
            if value == "__archive__":
                return ("archive", None)
            return ("move", value)
    say("     не понял ответ — пропускаю разметку")
    return None


def _execute_human_choice(service: TaskService, executor: MailExecutor, email: Email, action: str,
                          folder: str | None, ask, say) -> None:
    if action == "none":
        return
    if ask("     Выполнить это сейчас? [y/N] ").strip().lower() not in YES:
        return
    aid = service.store.propose_mail(action, email.mailbox, email.id, email.subject, folder, "исправление человека")
    try:
        executor.approve(aid)
        say(f"     ✓ выполнено (отменить: python -m app.cli mail undo {aid})")
    except ExecutionError as e:
        say(f"     ✗ не выполнено: {e}")


def triage_one(service: TaskService, executor: MailExecutor, policy: MailPolicy, email: Email,
               label_mode: bool = False, ask: Callable[[str], str] = input,
               say: Callable[[str], None] = print) -> int:
    """Разобрать одно письмо: агент → подтверждение задач → решение по ящику → запись в журнал."""
    say(f"\n=== {email.subject or '(без темы)'} — {email.sender} — {email.date:%Y-%m-%d}")
    result = service.process(email)
    say(f"агент: {result.answer}")
    say(f"(шагов {len(result.steps)}, токенов {result.total_tokens}, {result.seconds} с, {result.version})")
    if result.blocked:
        say(f"⚠ заблокированы попытки агента: {result.blocked}")

    mail_prop = next((p for p in result.proposals if p["kind"] in MAIL_KINDS), None)
    task_props = [p for p in result.proposals if p["kind"] not in MAIL_KINDS]
    log_id = service.store.log_triage(
        message_id=email.id, account_id=email.mailbox or "", sender=email.sender, subject=email.subject,
        email_date=email.date.isoformat(), has_attachments=bool(email.attachments),
        source_folder=email.folder or "", agent_action=mail_prop["kind"] if mail_prop else "none",
        agent_folder=mail_prop.get("folder") if mail_prop else None,
        agent_reason=mail_prop.get("reason", "") if mail_prop else "",
        tasks_proposed=len(task_props), version=result.version, request_id=result.request_id)

    # задачи — как раньше
    from .cli import describe  # локальный импорт: cli импортирует этот модуль
    for p in task_props:
        say(f"\n  [{p['action_id']}] {describe(p)}")
        if ask("  Применить? [y/N] ").strip().lower() in YES:
            service.store.approve(p["action_id"])
            say("  ✓ сохранено")
        else:
            service.store.reject(p["action_id"])
            say("  ✗ отклонено")

    # действие с ящиком
    if mail_prop:
        say(f"\n  [{mail_prop['action_id']}] {describe(mail_prop)}")
        if ask("  Применить? [y/N] ").strip().lower() in YES:
            try:
                executor.approve(mail_prop["action_id"])
                service.store.label_triage(log_id, "agree", mail_prop["kind"], mail_prop.get("folder"))
                say(f"  ✓ выполнено (отменить: python -m app.cli mail undo {mail_prop['action_id']})")
            except ExecutionError as e:
                say(f"  ✗ не выполнено: {e}")
            return log_id
        executor.reject(mail_prop["action_id"])
        say("  ✗ отклонено")
        choice = ask_correct(policy, ask, say, "  Куда правильно? (номер, Enter — пропустить) ")
        if choice is None:
            service.store.label_triage(log_id, "reject")
            return log_id
        action, folder = choice
        same = action == mail_prop["kind"] and folder == mail_prop.get("folder")
        service.store.label_triage(log_id, "agree" if same else "correct", action, folder)
        if not same:
            _execute_human_choice(service, executor, email, action, folder, ask, say)
        return log_id

    if label_mode:
        say("\n  Агент оставил письмо на месте.")
        choice = ask_correct(policy, ask, say, "  Верно? (Enter — да, или номер папки) ")
        if choice is None or choice == ("none", None):
            service.store.label_triage(log_id, "agree", "none", None)
        else:
            service.store.label_triage(log_id, "correct", *choice)
            _execute_human_choice(service, executor, email, choice[0], choice[1], ask, say)
    return log_id
