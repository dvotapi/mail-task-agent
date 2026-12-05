"""Классификатор писем: письмо → куда его деть (папка / архив / оставить во входящих).

Это «модельная функция» для курса «Жизненный цикл ML и LLM»:
  rules-v1 - baseline на правилах (без модели);
  llm-v1   - кандидат: один вызов LLM с принудительным инструментом classify (промпт triage-v1);
  llm-v2   - то же с промптом triage-v2 (сначала проверка «нужно ли действие»).
"""
from .base import KEEP, ARCHIVE, Prediction, labels_from_policy  # noqa: F401
from .registry import make_classifier  # noqa: F401
