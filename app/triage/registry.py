"""Создание классификатора по имени версии: rules-v1, llm-v1 (промпт triage-v1), llm-v2 (промпт triage-v2)."""
from __future__ import annotations

from ..config import Settings
from ..llm import LLMClient, OpenAICompatClient
from ..mail.policy import MailPolicy
from .base import labels_from_policy
from .llm import LLMClassifier
from .rules import RulesClassifier

LLM_PROMPTS = {"llm-v1": "triage-v1", "llm-v2": "triage-v2"}
VERSIONS = ("rules-v1", *LLM_PROMPTS)


def make_classifier(version: str, policy: MailPolicy, settings: Settings | None = None,
                    client: LLMClient | None = None, min_confidence: float = 0.6):
    labels = labels_from_policy(policy)
    if version == "rules-v1":
        return RulesClassifier(labels)
    if version in LLM_PROMPTS:
        settings = settings or Settings.from_env()
        return LLMClassifier(client or OpenAICompatClient(settings), labels, settings.llm_model,
                             prompt_version=LLM_PROMPTS[version], min_confidence=min_confidence)
    raise ValueError(f"неизвестная версия классификатора {version}; есть: {', '.join(VERSIONS)}")
