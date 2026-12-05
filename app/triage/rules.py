"""Baseline: правила по отправителю и теме, без модели.

Правила проверяются по порядку; первое сработавшее задаёт метку. Если ни одно не сработало
или подходящей папки нет в политике - письмо остаётся во входящих (keep).
"""
from __future__ import annotations

import re
import time
from email.utils import parseaddr

from ..models import Email
from .base import ARCHIVE, KEEP, Prediction

RULES_VERSION = "rules-v1"

# (какая папка по смыслу - ищем её в политике по окончанию пути, регулярное выражение по «отправитель + тема»)
RULES: list[tuple[str, str]] = [
    ("Путешествия", r"билет|бронирован|поезд|рейс|авиа|отел[ья]|travel|ржд|aeroflot|s7\b|tutu|ostrovok"),
    ("Чеки", r"кассов\w* чек|\bчек\b|ofd|офд|receipt"),
    ("Домашний интернет", r"интернет|провайдер|тариф|роутер|домру|дом\.ру|ростелеком|ttk|ттк"),
    ("КомПлатежи", r"квитанц|жку|жкх|ерц|коммунальн|лицев\w* счёт|лицев\w* счет|водоканал|энергосбыт|газпром межрег"),
    ("Скидки промокоды", r"скидк|промокод|распродаж|акци[яи]|sale|% ?off|\d+ ?%"),
    ("Покупки", r"заказ|доставк|пункт\w* выдачи|курьер|ozon|wildberries|market\.yandex|маркет|посылк"),
    (ARCHIVE, r"github|gitlab|digest|дайджест|newsletter|рассылк|новости|weekly|уведомлени|notification"),
]


def _match_label(target: str, labels: list[str]) -> str | None:
    if target in (ARCHIVE, KEEP):
        return target if target in labels else None
    return next((l for l in labels if l.split("|")[-1] == target), None)


class RulesClassifier:
    version = RULES_VERSION

    def __init__(self, labels: dict[str, str]):
        self.labels = list(labels)

    def predict(self, email: Email) -> Prediction:
        start = time.perf_counter()
        _, addr = parseaddr(email.sender)
        text = f"{addr} {email.sender} {email.subject}".lower().replace("ё", "е")
        for target, pattern in RULES:
            if re.search(pattern, text):
                label = _match_label(target, self.labels)
                if label:
                    return Prediction(label, 0.7, f"правило «{target}»", self.version,
                                      seconds=round(time.perf_counter() - start, 4), cost_usd=0.0)
        return Prediction(KEEP, 0.5, "ни одно правило не подошло", self.version,
                          seconds=round(time.perf_counter() - start, 4), cost_usd=0.0)
