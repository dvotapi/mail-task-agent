"""Мониторинг по журналу запросов: окна, пороги, сдвиг распределения меток."""
import json
from datetime import datetime, timedelta, timezone

from mlops.monitor import ALERT, main, psi, read_log, run

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
CFG = {"window_hours": 24, "min_requests": 5, "max_error_rate": 0.05, "max_fallback_rate": 0.2,
       "max_latency_p95_ms": 5000, "max_cost_per_1000_usd": 0.5, "max_label_psi": 0.25}


def rec(minutes_ago, label="keep", error=None, fallback=False, latency=1000, cost=0.0002, naive=False):
    ts = NOW - timedelta(minutes=minutes_ago)
    ts = ts.replace(tzinfo=None) if naive else ts
    return {"ts": ts.isoformat(timespec="seconds"), "release": 1, "label": label, "error": error,
            "fallback": fallback, "latency_ms": latency, "cost_usd": cost, "prompt_tokens": 1900,
            "completion_tokens": 40}


def write(tmp_path, rows, extra=""):
    log, cfg = tmp_path / "log.jsonl", tmp_path / "cfg.json"
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\n" + extra, encoding="utf-8")
    cfg.write_text(json.dumps(CFG), encoding="utf-8")
    return log, cfg


def statuses(report):
    return {c["metric"]: c["status"] for c in report["checks"]}


def test_normal_window(tmp_path):
    rows = [rec(60 * 30 + i, label=l) for i, l in enumerate(["keep", "archive"] * 5)]   # прошлые сутки
    rows += [rec(i, label=l) for i, l in enumerate(["keep", "archive"] * 5)]
    log, cfg = write(tmp_path, rows, extra="{битая строка\n")
    report = run(log, cfg, out_dir=tmp_path / "out", now=NOW)
    assert report["status"] == "ok" and report["summary"]["n"] == 10 and report["summary"]["prev_n"] == 10
    assert report["summary"]["label_psi"] == 0 and report["summary"]["cost_per_1000_usd"] == 0.2
    assert (tmp_path / "out" / "latest.json").exists() and (tmp_path / "out" / "history.jsonl").exists()


def test_model_outage_raises_alert(tmp_path):
    rows = [rec(i, error="модель недоступна", fallback=True, latency=50, cost=None) for i in range(8)]
    log, cfg = write(tmp_path, rows)
    report = run(log, cfg, out_dir=None, now=NOW)
    st = statuses(report)
    assert report["status"] == "alert" and st["error_rate"] == "alert" and st["fallback_rate"] == "alert"
    assert st["cost_per_1000_usd"] == "no_data"


def test_too_few_requests_is_not_alert(tmp_path):
    log, cfg = write(tmp_path, [rec(1, error="x", fallback=True)])
    report = run(log, cfg, out_dir=None, now=NOW)
    assert report["status"] == "no_data" and set(statuses(report).values()) == {"no_data"}


def test_label_shift_and_naive_timestamps(tmp_path):
    rows = [rec(60 * 30 + i, label="keep", naive=True) for i in range(10)]
    rows += [rec(i, label="archive") for i in range(10)]
    log, cfg = write(tmp_path, rows)
    report = run(log, cfg, out_dir=None, now=NOW)
    assert report["summary"]["prev_n"] == 10 and statuses(report)["label_psi"] == "alert"


def test_last_n_and_cli(tmp_path, monkeypatch):
    rows = [rec(i, latency=9000) for i in range(6)]
    log, cfg = write(tmp_path, rows)
    report = run(log, cfg, last=5, out_dir=None)
    assert report["summary"]["n"] == 5 and statuses(report)["latency_p95_ms"] == "alert"
    monkeypatch.setattr("mlops.monitor.OUT", tmp_path / "out")
    monkeypatch.setattr("mlops.monitor.CONFIG", cfg)
    assert main(["--log", str(log), "--last", "5"]) == ALERT


def test_psi_and_missing_log(tmp_path):
    assert psi({"a": 0.5, "b": 0.5}, {"a": 0.5, "b": 0.5}) == 0
    assert psi({"a": 1.0}, {}) is None
    assert read_log(tmp_path / "нет.jsonl") == []
