"""Создание классификатора по имени версии: rules-v1 или llm-v1 (промпт triage-v1)."""
from __future__ import annotations

from ..config import Settings
from ..llm import LLMClient, OpenAICompatClient
from ..mail.policy import MailPolicy
from .base import labels_from_policy
from .llm import LLMClassifier
from .rules import RulesClassifier

VERSIONS = ("rules-v1", "llm-v1")


def make_classifier(version: str, policy: MailPolicy, settings: Settings | None = None,
                    client: LLMClient | None = None, min_confidence: float = 0.6):
    labels = labels_from_policy(policy)
    if version == "rules-v1":
        return RulesClassifier(labels)
    if version == "llm-v1":
        settings = settings or Settings.from_env()
        return LLMClassifier(client or OpenAICompatClient(settings), labels, settings.llm_model,
                             prompt_version="triage-v1", min_confidence=min_confidence)
    raise ValueError(f"неизвестная версия классификатора {version}; есть: {', '.join(VERSIONS)}")
