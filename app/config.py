"""Настройки из переменных окружения (и файла .env, если он есть)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_dotenv(path: Path = ROOT / ".env") -> None:
    """Минимальный загрузчик .env: не перезаписывает уже заданные переменные."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.split(" #", 1)[0].strip().strip('"').strip("'")  # комментарий в конце строки
        os.environ.setdefault(key.strip(), value)


def _bool(name: str, default: bool) -> bool:
    return os.environ.get(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


def _abs(path: str) -> str:
    """Относительные пути — от корня проекта, а не от текущей папки."""
    if not path or path == ":memory:" or Path(path).is_absolute():
        return path
    return str(ROOT / path)


@dataclass
class Settings:
    # модель (vLLM курса, OpenAI-совместимый API)
    llm_base_url: str = "http://10.0.42.1:8082/v1"
    llm_api_key: str = "EMPTY"
    llm_model: str = "qwen3.6-27b"
    llm_thinking: bool = False          # рассуждения Qwen: медленнее, иногда точнее
    llm_timeout: float = 120.0
    llm_temperature: float = 0.0
    llm_retries: int = 5                # попыток при 429/5xx и обрыве связи
    # агент
    prompt_version: str = "v2"          # v1 — baseline, v2 — улучшенная версия
    max_steps: int = 8                  # лимит шагов цикла агента
    max_email_chars: int = 12000        # длинные письма обрезаем
    # пользователь, чьи задачи собираем
    user_name: str = "Пользователь"
    user_emails: list[str] = field(default_factory=list)
    # почта через Fluxmail (https://fluxmail.ai): два ключа с минимальными правами
    fluxmail_api_url: str = "http://localhost:8977/api/v1"
    fluxmail_account_id: str = ""
    fluxmail_read_key: str = ""         # профиль read-only: сборщик почты
    fluxmail_organize_key: str = ""     # mail.read + mail.organize: только исполнитель после подтверждения
    mail_policy_path: str = str(ROOT / "config" / "folders.json")
    # Telegram-бот
    telegram_bot_token: str = ""
    telegram_allowed_user_id: int = 0   # бот отвечает только этому пользователю
    bot_triage_every_min: int = 0       # разбирать почту каждые N минут; 0 — только по команде /triage
    bot_triage_batch: int = 10          # сколько новых писем за один разбор
    bot_digest_time: str = ""           # «08:00» — каждое утро присылать план на день; пусто — не присылать
    # хранилище и журналы
    db_path: str = str(ROOT / "data" / "tasks.db")
    trace_dir: str = ""                 # пусто — трейсы не пишем
    log_path: str = str(ROOT / "logs" / "requests.jsonl")

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv()
        e = os.environ
        s = cls()
        s.llm_base_url = e.get("LLM_BASE_URL", s.llm_base_url)
        s.llm_api_key = e.get("LLM_API_KEY", s.llm_api_key)
        s.llm_model = e.get("LLM_MODEL", s.llm_model)
        s.llm_thinking = _bool("LLM_THINKING", s.llm_thinking)
        s.llm_timeout = float(e.get("LLM_TIMEOUT", s.llm_timeout))
        s.llm_temperature = float(e.get("LLM_TEMPERATURE", s.llm_temperature))
        s.llm_retries = int(e.get("LLM_RETRIES", s.llm_retries))
        s.prompt_version = e.get("PROMPT_VERSION", s.prompt_version)
        s.max_steps = int(e.get("MAX_STEPS", s.max_steps))
        s.max_email_chars = int(e.get("MAX_EMAIL_CHARS", s.max_email_chars))
        s.user_name = e.get("USER_NAME", s.user_name)
        s.user_emails = [x.strip().lower() for x in e.get("USER_EMAILS", "").split(",") if x.strip()]
        s.fluxmail_api_url = e.get("FLUXMAIL_API_URL", s.fluxmail_api_url)
        s.fluxmail_account_id = e.get("FLUXMAIL_ACCOUNT_ID", s.fluxmail_account_id)
        s.fluxmail_read_key = e.get("FLUXMAIL_READ_KEY", s.fluxmail_read_key)
        s.fluxmail_organize_key = e.get("FLUXMAIL_ORGANIZE_KEY", s.fluxmail_organize_key)
        s.mail_policy_path = _abs(e.get("MAIL_POLICY", s.mail_policy_path))
        s.telegram_bot_token = e.get("TELEGRAM_BOT_TOKEN", s.telegram_bot_token)
        s.telegram_allowed_user_id = int(e.get("TELEGRAM_ALLOWED_USER_ID") or 0)
        s.bot_triage_every_min = int(e.get("BOT_TRIAGE_EVERY_MIN") or 0)
        s.bot_triage_batch = int(e.get("BOT_TRIAGE_BATCH") or s.bot_triage_batch)
        s.bot_digest_time = e.get("BOT_DIGEST_TIME", s.bot_digest_time)
        s.db_path = _abs(e.get("DB_PATH", s.db_path))
        s.trace_dir = _abs(e.get("TRACE_DIR", s.trace_dir))
        s.log_path = _abs(e.get("LOG_PATH", s.log_path))
        return s

    def version_id(self) -> str:
        """Идентификатор версии логики: промпт + модель + режим рассуждений."""
        commit = os.environ.get("GIT_COMMIT", "dev")[:8]
        thinking = "think" if self.llm_thinking else "fast"
        return f"prompt-{self.prompt_version}/{self.llm_model}/{thinking}/{commit}"
