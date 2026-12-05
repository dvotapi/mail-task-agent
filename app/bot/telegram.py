"""Минимальный клиент Telegram Bot API (https://core.telegram.org/bots/api) на httpx.

Только то, что нужно боту: получить обновления (long polling), отправить и изменить сообщение,
ответить на нажатие кнопки. Текст отправляется без разметки — содержимое чужих писем
не может сломать форматирование.
"""
from __future__ import annotations

from typing import Any

import httpx

MAX_TEXT = 4000  # лимит Telegram — 4096 символов


class TelegramError(RuntimeError):
    pass


def keyboard(rows: list[list[tuple[str, str]]]) -> dict:
    """[[('✓ Да', 'm:ok:1'), ...], ...] → inline-клавиатура."""
    return {"inline_keyboard": [[{"text": t, "callback_data": d} for t, d in row] for row in rows]}


def clip(text: str) -> str:
    return text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 20] + "\n…(обрезано)"


class TelegramAPI:
    def __init__(self, token: str, http: httpx.Client | None = None):
        if not token:
            raise TelegramError("не задан TELEGRAM_BOT_TOKEN")
        self.base = f"https://api.telegram.org/bot{token}"
        self._http = http or httpx.Client(timeout=60)

    def _call(self, method: str, **params: Any) -> Any:
        params = {k: v for k, v in params.items() if v is not None}
        try:
            r = self._http.post(f"{self.base}/{method}", json=params)
            data = r.json()
        except (httpx.HTTPError, ValueError) as e:
            raise TelegramError(f"{method}: {type(e).__name__}") from e  # без URL: в нём токен
        if not data.get("ok"):
            raise TelegramError(f"{method}: {data.get('description', 'ошибка')}")
        return data["result"]

    def get_updates(self, offset: int | None, timeout: int = 25) -> list[dict]:
        return self._call("getUpdates", offset=offset, timeout=timeout,
                          allowed_updates=["message", "callback_query"])

    def send(self, chat_id: int, text: str, markup: dict | None = None) -> dict:
        return self._call("sendMessage", chat_id=chat_id, text=clip(text), reply_markup=markup,
                          link_preview_options={"is_disabled": True})

    def edit(self, chat_id: int, message_id: int, text: str, markup: dict | None = None) -> None:
        try:
            self._call("editMessageText", chat_id=chat_id, message_id=message_id, text=clip(text),
                       reply_markup=markup, link_preview_options={"is_disabled": True})
        except TelegramError as e:
            if "message is not modified" not in str(e):
                raise

    def answer(self, callback_id: str, text: str | None = None) -> None:
        self._call("answerCallbackQuery", callback_query_id=callback_id, text=text)

    def set_commands(self, commands: list[tuple[str, str]]) -> None:
        self._call("setMyCommands", commands=[{"command": c, "description": d} for c, d in commands])
