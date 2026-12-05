"""Классификатор писем: письмо → куда его деть (папка / архив / оставить во входящих).

Это «модельная функция» для курса «Жизненный цикл ML и LLM»:
  rules-v1 - baseline на правилах (без модели);
  llm-v1   - кандидат: один вызов LLM с принудительным инструментом classify.
"""
from .base import KEEP, ARCHIVE, Prediction, labels_from_policy  # noqa: F401
from .registry import make_classifier  # noqa: F401
