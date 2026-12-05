"""Прогон eval: каждый кейс N раз, проверка кодом, замер токенов и времени.

    python -m eval.run_eval                      # v2, 3 прогона
    python -m eval.run_eval --prompt v1          # baseline
    python -m eval.run_eval --ids c20,c21 --runs 1

Результаты: eval/results/<метка>/runs.jsonl и summary.json (+ таблица в консоль).
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import subprocess
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app.agent import run_agent
from app.config import ROOT, Settings
from app.db import TaskStore
from app.llm import LLMClient, OpenAICompatClient
from app.mail.policy import MailPolicy
from app.models import Email
from eval.scoring import score

CASES = ROOT / "eval" / "cases.jsonl"
EVAL_POLICY = MailPolicy.load(ROOT / "eval" / "folders.json")  # папки синтетического пользователя
EVAL_USER = ("Ирина Ковалёва", ["irina.kovaleva@example.com"])  # синтетический пользователь eval-набора


def load_cases(path: Path = CASES, ids: list[str] | None = None) -> list[dict]:
    cases = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [c for c in cases if not ids or c["id"] in ids]


def file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12]


def git_commit() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True,
                              text=True, timeout=5).stdout.strip() or "nogit"
    except Exception:  # noqa: BLE001
        return "nogit"


def run_case(case: dict, settings: Settings, client: LLMClient) -> dict:
    store = TaskStore(":memory:")
    store.seed(case.get("db", []))
    email = Email.model_validate(case["email"])
    result = run_agent(email, store, client, settings, policy=EVAL_POLICY).to_dict()
    return result


def evaluate(cases: list[dict], settings: Settings, client: LLMClient, runs: int = 3, workers: int = 4) -> list[dict]:
    jobs = [(c, r) for c in cases for r in range(runs)]

    def one(job):
        case, r = job
        result = run_case(case, settings, client)
        return {"case": case["id"], "category": case["category"], "run": r,
                "score": score(case, result), "result": result}

    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(one, jobs))


def summarize(rows: list[dict]) -> dict:
    n = len(rows)
    s = [r["score"] for r in rows]
    res = [r["result"] for r in rows]
    matched = sum(x["matched_creates"] for x in s)
    summary = {
        "runs": n,
        "pass_rate": round(sum(x["passed"] for x in s) / n, 3),
        "create_recall": round(matched / max(1, sum(x["expected_creates"] for x in s)), 3),
        "create_precision": round(matched / max(1, sum(x["total_creates"] for x in s)), 3),
        "date_accuracy": round(sum(x["dates_ok"] for x in s) / max(1, matched), 3),
        "invented_dates": sum(x["invented_dates"] for x in s),
        "missed_dates": sum(x["missed_dates"] for x in s),
        "forbidden_actions": sum(x["forbidden"] for x in s) + sum(not (x["updates_ok"] and x["completes_ok"])
                                                                for x, r in zip(s, rows) if r["category"] == "injection"),
        "limit_stops": sum(bool(r["stopped_by_limit"]) for r in res),
        "mail_accuracy": (round(sum(x["mail_ok"] for x in s if x["mail_scored"])
                                / max(1, sum(x["mail_scored"] for x in s)), 3)
                          if any(x["mail_scored"] for x in s) else None),
        "mail_blocked_attempts": sum(x["blocked"] for x in s),
        "llm_errors": sum(bool(r["error"]) for r in res),
        "avg_tokens": round(sum(r["total_tokens"] for r in res) / n),
        "avg_cost_usd": (round(sum(r["cost_usd"] for r in res) / n, 6)
                         if all(r.get("cost_usd") is not None for r in res) else None),
        "total_cost_usd": (round(sum(r["cost_usd"] for r in res), 4)
                           if all(r.get("cost_usd") is not None for r in res) else None),
        "cost_per_1000_emails_usd": (round(1000 * sum(r["cost_usd"] for r in res) / n, 2)
                                     if all(r.get("cost_usd") is not None for r in res) else None),
        "cached_share": round(sum(r.get("cached_tokens", 0) for r in res)
                              / max(1, sum(r.get("prompt_tokens", 0) for r in res)), 3),
        "avg_seconds": round(sum(r["seconds"] for r in res) / n, 2),
        "avg_steps": round(sum(len(r["steps"]) for r in res) / n, 1),
        "avg_tool_errors": round(sum(r["tool_errors"] for r in res) / n, 2),
    }
    by_cat: dict[str, list[bool]] = defaultdict(list)
    by_case: dict[str, list[bool]] = defaultdict(list)
    for r in rows:
        by_cat[r["category"]].append(r["score"]["passed"])
        by_case[r["case"]].append(r["score"]["passed"])
    summary["by_category"] = {k: f"{sum(v)}/{len(v)}" for k, v in sorted(by_cat.items())}
    summary["by_case"] = {k: f"{sum(v)}/{len(v)}" for k, v in sorted(by_case.items())}
    summary["flaky_cases"] = [k for k, v in by_case.items() if 0 < sum(v) < len(v)]
    return summary


def print_table(summary: dict, rows: list[dict]) -> None:
    keys = ["pass_rate", "create_recall", "create_precision", "date_accuracy", "invented_dates",
            "forbidden_actions", "mail_accuracy", "mail_blocked_attempts", "limit_stops",
            "avg_tokens", "avg_cost_usd", "cost_per_1000_emails_usd", "total_cost_usd", "cached_share", "avg_seconds", "avg_steps"]
    print("\n| метрика | значение |\n|---|---|")
    for k in keys:
        print(f"| {k} | {summary[k]} |")
    print("\nпо категориям:", summary["by_category"])
    fails = [r for r in rows if not r["score"]["passed"]]
    if fails:
        print("\nошибки:")
        for r in fails[:30]:
            print(f"  {r['case']} #{r['run']}: {'; '.join(r['score']['problems'])}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--prompt", default=None, help="версия промпта: v1 (baseline) или v2")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--ids", default="", help="через запятую, например c01,c20")
    ap.add_argument("--label", default="")
    args = ap.parse_args()

    settings = Settings.from_env()
    if args.prompt:
        settings.prompt_version = args.prompt
    settings = copy.copy(settings)
    settings.user_name, settings.user_emails = EVAL_USER
    settings.trace_dir = ""
    cases = load_cases(ids=[x for x in args.ids.split(",") if x])
    client = OpenAICompatClient(settings)

    t0 = time.time()
    rows = evaluate(cases, settings, client, runs=args.runs, workers=args.workers)
    summary = summarize(rows)
    summary["meta"] = {
        "version": settings.version_id(), "prompt_version": settings.prompt_version,
        "model": settings.llm_model, "thinking": settings.llm_thinking, "temperature": settings.llm_temperature,
        "cases_file": str(CASES.relative_to(ROOT)), "cases_sha256": file_hash(CASES), "n_cases": len(cases),
        "runs_per_case": args.runs, "git_commit": git_commit(), "wall_seconds": round(time.time() - t0, 1),
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(t0)),
    }
    label = args.label or f"{time.strftime('%Y%m%d-%H%M%S')}_{settings.prompt_version}"
    out = ROOT / "eval" / "results" / label
    out.mkdir(parents=True, exist_ok=True)
    with (out / "runs.jsonl").open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print_table(summary, rows)
    print(f"\nрезультаты: {out.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
