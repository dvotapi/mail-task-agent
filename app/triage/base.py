"""Метки и результат классификации."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Protocol

from ..mail.policy import MailPolicy
from ..models import Email

KEEP = "keep"          # оставить во входящих: требует внимания человека
ARCHIVE = "archive"    # в архив


def labels_from_policy(policy: MailPolicy) -> dict[str, str]:
    """Метка → описание. Метки папок - их полные пути, как в config/folders.json."""
    labels = {KEEP: "письмо требует внимания человека: работа, поручения, личная переписка, "
                    "безопасность, всё необычное и неясное"}
    labels.update(policy.folders)
    if policy.allow_archive:
        labels[ARCHIVE] = policy.archive_description
    return labels


@dataclass
class Prediction:
    label: str
    confidence: float
    reason: str = ""
    version: str = ""
    raw_label: str | None = None      # что ответила модель до правил безопасности
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    seconds: float = 0.0
    cost_usd: float | None = None
    error: str | None = None
    extra: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


class Classifier(Protocol):
    version: str

    def predict(self, email: Email) -> Prediction: ...
