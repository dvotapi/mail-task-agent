"""Запуск бота: python -m app.bot"""
from ..cli import mail_clients
from ..config import Settings
from ..llm import OpenAICompatClient
from ..mail.executor import MailExecutor
from ..service import TaskService, policy_for
from .bot import MailBot
from .telegram import TelegramAPI


def main() -> None:
    s = Settings.from_env()
    policy = policy_for(s)
    if policy is None:
        raise SystemExit("боту нужен PROMPT_VERSION=v4 (агент с действиями в ящике)")
    service = TaskService(s, OpenAICompatClient(s), policy=policy)
    reader, organizer = mail_clients(s)
    bot = MailBot(TelegramAPI(s.telegram_bot_token), service, reader,
                  MailExecutor(service.store, organizer, policy), policy, s.telegram_allowed_user_id,
                  triage_batch=s.bot_triage_batch, triage_every_min=s.bot_triage_every_min,
                  digest_time=s.bot_digest_time)
    try:
        bot.run()
    except KeyboardInterrupt:
        print("остановлен")


if __name__ == "__main__":
    main()
