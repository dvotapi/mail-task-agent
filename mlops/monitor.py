"""Мониторинг сервиса классификации по журналу запросов logs/triage_requests.jsonl.

    python -m mlops.monitor                  # последние 24 часа (окно из config/monitoring.json)
    python -m mlops.monitor --hours 1
    python -m mlops.monitor --last 100       # последние 100 запросов

Считает за окно: число запросов, долю сбоев модели, долю fallback (keep по правилу безопасности),
задержку p50/p95, стоимость на 1000 писем, распределение меток и его сдвиг (PSI) относительно
предыдущего окна такого же размера. Сравнивает с порогами config/monitoring.json.

Пишет logs/monitoring/latest.json и добавляет строку в logs/monitoring/history.jsonl.
Коды выхода: 0 - норма или мало данных, 2 - сработал порог (тревога).
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.config import ROOT

LOG = ROOT / "logs" / "triage_requests.jsonl"
CONFIG = ROOT / "config" / "monitoring.json"
OUT = ROOT / "logs" / "monitoring"
ALERT = 2
EPS = 1e-4


def read_log(path: Path) -> list[dict]:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue   # недописанная строка не должна ломать мониторинг
    return rows


def split_windows(rows: list[dict], hours: float | None, last: int | None,
                  now: datetime | None = None) -> tuple[list[dict], list[dict]]:
    """Текущее окно и предыдущее окно такого же размера (для сдвига распределения)."""
    if last:
        return rows[-last:], rows[-2 * last:-last] if len(rows) > last else []
    now = now or datetime.now(timezone.utc)
    start, prev_start = now - timedelta(hours=hours), now - timedelta(hours=2 * hours)
    cur, prev = [], []
    for r in rows:
        try:
            ts = datetime.fromisoformat(r["ts"])
        except (KeyError, ValueError):
            continue
        if ts.tzinfo is None:   # старые записи без пояса: сервис в Docker пишет время UTC
            ts = ts.replace(tzinfo=timezone.utc)
        if start <= ts <= now:
            cur.append(r)
        elif prev_start <= ts < start:
            prev.append(r)
    return cur, prev


def percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    k = (len(s) - 1) * q
    lo, hi = math.floor(k), math.ceil(k)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def _round(x: float | None) -> int | None:
    return None if x is None else int(round(x))


def distribution(rows: list[dict]) -> dict[str, float]:
    c = Counter(r.get("label", "?") for r in rows)
    n = sum(c.values())
    return {k: v / n for k, v in sorted(c.items())} if n else {}


def psi(cur: dict[str, float], ref: dict[str, float]) -> float | None:
    """Population Stability Index по меткам: < 0.1 сдвига нет, 0.1-0.25 заметный, > 0.25 сильный."""
    if not cur or not ref:
        return None
    total = 0.0
    for k in set(cur) | set(ref):
        p, q = max(cur.get(k, 0.0), EPS), max(ref.get(k, 0.0), EPS)
        total += (p - q) * math.log(p / q)
    return round(total, 4)


def summarize(rows: list[dict], prev: list[dict]) -> dict:
    n = len(rows)
    latency = [r["latency_ms"] for r in rows if r.get("latency_ms") is not None]
    costs = [r["cost_usd"] for r in rows if r.get("cost_usd") is not None]
    return {
        "n": n,
        "error_rate": round(sum(bool(r.get("error")) for r in rows) / n, 4) if n else None,
        "fallback_rate": round(sum(bool(r.get("fallback")) for r in rows) / n, 4) if n else None,
        "latency_p50_ms": _round(percentile(latency, 0.5)),
        "latency_p95_ms": _round(percentile(latency, 0.95)),
        "cost_per_1000_usd": round(sum(costs) / len(costs) * 1000, 4) if costs else None,
        "avg_tokens": round(sum((r.get("prompt_tokens") or 0) + (r.get("completion_tokens") or 0)
                                for r in rows) / n) if n else None,
        "labels": distribution(rows),
        "label_psi": psi(distribution(rows), distribution(prev)),
        "prev_n": len(prev),
        "releases": dict(Counter(str(r.get("release")) for r in rows)),
    }


def check(summary: dict, cfg: dict) -> list[dict]:
    """Сравнение с порогами. status: ok / alert / no_data."""
    rules = [("error_rate", "max_error_rate", "доля сбоев модели"),
             ("fallback_rate", "max_fallback_rate", "доля keep по правилу безопасности"),
             ("latency_p95_ms", "max_latency_p95_ms", "задержка p95, мс"),
             ("cost_per_1000_usd", "max_cost_per_1000_usd", "стоимость на 1000 писем, $"),
             ("label_psi", "max_label_psi", "сдвиг распределения меток (PSI)")]
    out = []
    enough = summary["n"] >= cfg["min_requests"]
    for key, limit_key, title in rules:
        value, limit = summary.get(key), cfg[limit_key]
        if value is None or not enough or (key == "label_psi" and summary["prev_n"] < cfg["min_requests"]):
            status = "no_data"
        else:
            status = "alert" if value > limit else "ok"
        out.append({"metric": key, "title": title, "value": value, "limit": limit, "status": status})
    return out


_DEFAULT = object()


def run(log_path: Path | None = None, cfg_path: Path | None = None, hours: float | None = None,
        last: int | None = None, out_dir=_DEFAULT, now: datetime | None = None) -> dict:
    """out_dir=None - отчёт не сохранять; по умолчанию logs/monitoring."""
    log_path, cfg_path = log_path or LOG, cfg_path or CONFIG
    out_dir = OUT if out_dir is _DEFAULT else out_dir
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    if not last and not hours:
        hours = cfg["window_hours"]
    rows = read_log(log_path)
    cur, prev = split_windows(rows, hours, last, now)
    summary = summarize(cur, prev)
    checks = check(summary, cfg)
    alerts = [c for c in checks if c["status"] == "alert"]
    status = "alert" if alerts else ("no_data" if summary["n"] < cfg["min_requests"] else "ok")
    report = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "window": f"{last} запросов" if last else f"{hours} ч",
              "status": status, "summary": summary, "checks": checks}
    if out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "latest.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        with (out_dir / "history.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": report["ts"], "status": status, "window": report["window"],
                                **{c["metric"]: c["value"] for c in checks}, "n": summary["n"]},
                               ensure_ascii=False) + "\n")
    return report


def render(report: dict) -> str:
    s = report["summary"]
    head = {"ok": "НОРМА", "alert": "ТРЕВОГА", "no_data": "МАЛО ДАННЫХ"}[report["status"]]
    lines = [f"мониторинг: {head}, окно {report['window']}, запросов {s['n']} "
             f"(в предыдущем окне {s['prev_n']}), выпуски {s['releases']}", "",
             "| метрика | значение | порог | статус |", "|---|---|---|---|"]
    mark = {"ok": "норма", "alert": "ТРЕВОГА", "no_data": "мало данных"}
    for c in report["checks"]:
        lines.append(f"| {c['title']} | {c['value']} | {c['limit']} | {mark[c['status']]} |")
    lines += ["", f"задержка p50: {s['latency_p50_ms']} мс, токенов на письмо: {s['avg_tokens']}",
              "метки: " + ", ".join(f"{k} {v:.0%}" for k, v in s["labels"].items())]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m mlops.monitor")
    ap.add_argument("--hours", type=float)
    ap.add_argument("--last", type=int)
    ap.add_argument("--log", default=os.environ.get("TRIAGE_LOG") or str(LOG))
    args = ap.parse_args(argv)
    report = run(Path(args.log), hours=args.hours, last=args.last)
    print(render(report))
    return ALERT if report["status"] == "alert" else 0


if __name__ == "__main__":
    sys.exit(main())
