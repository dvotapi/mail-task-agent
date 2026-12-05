"""Клиенты модели.

OpenAICompatClient — вызов vLLM курса (OpenAI-совместимый /chat/completions).
ScriptedClient     — подменная модель для тестов и CI: отдаёт заранее заданные ответы,
                     сеть и ключ не нужны.
"""
from __future__ import annotations

import json
import time
import os
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from .config import Settings


class LLMError(RuntimeError):
    """Модель недоступна или ответила некорректно."""


@dataclass
class LLMReply:
    message: dict[str, Any]           # {"role": "assistant", "content": ..., "tool_calls": [...]}
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0            # из prompt_tokens — прочитано из кэша провайдера (дешевле)


class LLMClient(Protocol):
    def chat(self, messages: list[dict], tools: list[dict] | None = None,
             tool_choice: dict | None = None) -> LLMReply: ...


class OpenAICompatClient:
    def __init__(self, settings: Settings):
        self.s = settings
        self._http = httpx.Client(timeout=settings.llm_timeout, trust_env=False)

    def chat(self, messages: list[dict], tools: list[dict] | None = None,
             tool_choice: dict | None = None) -> LLMReply:
        body: dict[str, Any] = {
            "model": self.s.llm_model,
            "messages": messages,
            "temperature": self.s.llm_temperature,
        }
        if tools:
            body["tools"] = tools
        if tool_choice:
            body["tool_choice"] = tool_choice
        if not self.s.llm_thinking and os.environ.get("LLM_VLLM", "false") == "true":
            body["chat_template_kwargs"] = {"enable_thinking": False}
        last = max(1, self.s.llm_retries) - 1
        try:
            for attempt in range(last + 1):
                try:
                    r = self._http.post(
                        f"{self.s.llm_base_url.rstrip('/')}/chat/completions",
                        json=body,
                        headers={"Authorization": f"Bearer {self.s.llm_api_key}"},
                    )
                except httpx.TransportError:  # обрыв соединения — тоже повторяем
                    if attempt == last:
                        raise
                    time.sleep(2 ** attempt)
                    continue
                if r.status_code not in (429, 500, 502, 503) or attempt == last:
                    break
                time.sleep(2 ** attempt)
            r.raise_for_status()
            data = r.json()
        except (httpx.HTTPError, ValueError) as e:
            raise LLMError(f"модель недоступна: {e}") from e
        try:
            msg = data["choices"][0]["message"]
        except (KeyError, IndexError) as e:
            raise LLMError(f"неожиданный ответ модели: {str(data)[:300]}") from e
        usage = data.get("usage") or {}
        return LLMReply(
            message=msg,
            prompt_tokens=int(usage.get("prompt_tokens", 0)),
            completion_tokens=int(usage.get("completion_tokens", 0)),
            cached_tokens=int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0),
        )


def tool_call(name: str, args: dict, call_id: str | None = None) -> dict:
    """Собрать tool_call в формате OpenAI (для ScriptedClient и тестов)."""
    return {
        "id": call_id or f"call_{name}",
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
    }


@dataclass
class ScriptedClient:
    """Возвращает ответы по очереди. Элемент — список tool_call или строка (финальный текст)."""
    script: list[list[dict] | str]
    calls: list[list[dict]] = field(default_factory=list)

    def chat(self, messages: list[dict], tools: list[dict] | None = None,
             tool_choice: dict | None = None) -> LLMReply:
        self.calls.append(messages)
        if not self.script:
            return LLMReply({"role": "assistant", "content": "Готово."}, 10, 2)
        step = self.script.pop(0)
        if isinstance(step, str):
            return LLMReply({"role": "assistant", "content": step}, 100, 10)
        return LLMReply({"role": "assistant", "content": None, "tool_calls": step}, 100, 20)
