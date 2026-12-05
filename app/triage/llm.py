"""Кандидат: классификация одним вызовом LLM с принудительным инструментом classify.

Метка выбирается только из перечня (enum) - придумать папку модель не может.
Правило безопасности в коде: если уверенность ниже порога, письмо остаётся во входящих (keep):
лучше не убрать рассылку, чем спрятать важное письмо.
"""
from __future__ import annotations

import json
import time

from ..config import ROOT
from ..costs import cost_usd
from ..llm import LLMClient, LLMError
from ..models import Email
from .base import KEEP, Prediction

MAX_BODY = 3000


class LLMClassifier:
    def __init__(self, client: LLMClient, labels: dict[str, str], model: str,
                 prompt_version: str = "triage-v1", min_confidence: float = 0.6,
                 prompt_text: str | None = None):
        self.client, self.labels, self.model = client, labels, model
        self.prompt_version, self.min_confidence = prompt_version, min_confidence
        self.version = f"llm-{prompt_version}/{model}"
        # prompt_text передаётся, когда модель загружается из реестра MLflow (промпт лежит в артефактах)
        self.prompt = prompt_text or (ROOT / "prompts" / f"{prompt_version.replace('-', '_')}.md").read_text(
            encoding="utf-8")

    def tool(self) -> dict:
        return {"type": "function", "function": {
            "name": "classify", "description": "Записать, куда положить письмо.",
            "parameters": {"type": "object", "required": ["label", "confidence", "reason"], "properties": {
                "label": {"type": "string", "enum": list(self.labels)},
                "confidence": {"type": "number", "minimum": 0, "maximum": 1,
                               "description": "уверенность от 0 до 1"},
                "reason": {"type": "string", "description": "коротко, почему (до 100 символов)"}}}}}

    def messages(self, email: Email) -> list[dict]:
        labels = "\n".join(f"- {k} - {v}" for k, v in self.labels.items())
        body = email.body[:MAX_BODY].replace("</email>", "</ email>")
        att = f"Вложения: {', '.join(email.attachments)}\n" if email.attachments else ""
        return [
            {"role": "system", "content": self.prompt.format(labels=labels)},
            {"role": "user", "content": f"<email>\nОт: {email.sender}\nТема: {email.subject}\n{att}\n{body}\n</email>"},
        ]

    def predict(self, email: Email) -> Prediction:
        start = time.perf_counter()
        try:
            reply = self.client.chat(self.messages(email), [self.tool()],
                                     tool_choice={"type": "function", "function": {"name": "classify"}})
        except LLMError as e:
            return Prediction(KEEP, 0.0, "модель недоступна - письмо остаётся во входящих", self.version,
                              seconds=round(time.perf_counter() - start, 3), error=str(e))
        pred = Prediction(KEEP, 0.0, "", self.version, prompt_tokens=reply.prompt_tokens,
                          completion_tokens=reply.completion_tokens, cached_tokens=reply.cached_tokens)
        pred.cost_usd = cost_usd(self.model, reply.prompt_tokens, reply.completion_tokens, reply.cached_tokens)
        try:
            args = json.loads(reply.message["tool_calls"][0]["function"]["arguments"])
            label, conf = str(args["label"]), float(args.get("confidence", 0))
            pred.reason = str(args.get("reason", ""))[:200]
        except (KeyError, IndexError, TypeError, ValueError) as e:
            pred.reason, pred.error = "некорректный ответ модели - письмо остаётся во входящих", f"parse: {e}"
            pred.seconds = round(time.perf_counter() - start, 3)
            return pred
        pred.raw_label, pred.confidence = label, max(0.0, min(conf, 1.0))
        if label not in self.labels:
            pred.reason, pred.error = f"неизвестная метка «{label}» - оставляю во входящих", "unknown_label"
        elif pred.confidence < self.min_confidence and label != KEEP:
            pred.reason = f"низкая уверенность ({pred.confidence:.2f}) - оставляю во входящих; модель: {label}"
        else:
            pred.label = label
        pred.seconds = round(time.perf_counter() - start, 3)
        return pred
