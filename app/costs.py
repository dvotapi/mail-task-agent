"""Стоимость вызовов модели по таблице цен config/pricing.json (USD за 1 млн токенов)."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path

from .config import ROOT

PRICING = ROOT / "config" / "pricing.json"


@lru_cache(maxsize=1)
def prices() -> dict:
    data = json.loads(PRICING.read_text(encoding="utf-8")) if PRICING.exists() else {}
    return {k: v for k, v in data.items() if not k.startswith("_")}


def cost_usd(model: str, prompt_tokens: int, completion_tokens: int, cached_tokens: int = 0) -> float | None:
    """None — цена модели неизвестна (бесплатные модели и сервер курса добавьте в pricing.json с нулями)."""
    p = prices().get(model)
    if not p:
        return None
    cached = min(cached_tokens, prompt_tokens)
    usd = ((prompt_tokens - cached) * p["input"] + cached * p.get("cache_read", p["input"])
           + completion_tokens * p["output"]) / 1_000_000
    return round(usd, 6)


def spend_from_log(log_path: str | Path, days: int, today: date | None = None) -> dict:
    """Сумма по журналу запросов (logs/requests.jsonl) за последние `days` дней, включая сегодня."""
    today = today or date.today()
    since = today - timedelta(days=days - 1)
    total, emails, unknown, tokens = 0.0, 0, 0, 0
    path = Path(log_path)
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if rec.get("event") != "process":
                continue
            try:
                day = datetime.fromisoformat(rec["ts"]).date()
            except (KeyError, ValueError):
                continue
            if not since <= day <= today:
                continue
            emails += 1
            tokens += int(rec.get("tokens") or 0)
            if rec.get("cost_usd") is None:
                unknown += 1
            else:
                total += float(rec["cost_usd"])
    return {"days": days, "emails": emails, "tokens": tokens, "cost_usd": round(total, 4),
            "per_email_usd": round(total / emails, 6) if emails else None, "unknown_price": unknown}
