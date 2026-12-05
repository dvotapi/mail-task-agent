"""Стоимость всех прогонов eval задним числом — по токенам из runs.jsonl и ценам config/pricing.json.

    python -m eval.costs_table            # таблица в консоль (markdown)
"""
from __future__ import annotations

import json

from app.config import ROOT
from app.costs import cost_usd


def main() -> None:
    rows = []
    for d in sorted((ROOT / "eval" / "results").glob("*/")):
        summary, runs = d / "summary.json", d / "runs.jsonl"
        if not (summary.exists() and runs.exists()):
            continue
        meta = json.loads(summary.read_text(encoding="utf-8")).get("meta", {})
        model = meta.get("model", "")
        res = [json.loads(line)["result"] for line in runs.read_text(encoding="utf-8").splitlines() if line.strip()]
        costs = [cost_usd(model, r.get("prompt_tokens", 0), r.get("completion_tokens", 0), r.get("cached_tokens", 0))
                 for r in res]
        known = [c for c in costs if c is not None]
        total = sum(known) if len(known) == len(costs) else None
        rows.append((d.name, model, meta.get("prompt_version", ""), len(res),
                     round(sum(r["total_tokens"] for r in res) / max(1, len(res))), total,
                     total / len(res) * 1000 if total is not None and res else None))
    print("| прогон | модель | промпт | прогонов | токенов/письмо | стоимость прогона | за 1000 писем |")
    print("|---|---|---|---|---|---|---|")
    for name, model, pv, n, tok, total, per1000 in rows:
        t = f"${total:.4f}" if total is not None else "—"
        p = f"${per1000:.2f}" if per1000 is not None else "—"
        print(f"| {name} | {model} | {pv} | {n} | {tok} | {t} | {p} |")
    known_total = sum(r[5] for r in rows if r[5] is not None)
    print(f"\nИтого по прогонам с известной ценой: ${known_total:.3f}")


if __name__ == "__main__":
    main()
