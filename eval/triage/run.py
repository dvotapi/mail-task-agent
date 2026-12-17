"""Оценка классификатора писем.

    python -m eval.triage.run --version rules-v1                    # baseline
    python -m eval.triage.run --version llm-v2                      # кандидат (нужна модель)
    python -m eval.triage.run --version llm-v2 --cases holdout      # отложенный набор
    python -m eval.triage.run --version llm-v1 --ids t01,b03        # отдельные письма

Наборы: v1 - eval/triage/cases_v1.jsonl (основной, по нему подбирался промпт),
holdout - eval/triage/holdout_v1.jsonl (написан до первого прогона llm-v2, промпт по нему не правится).

Результаты: eval/results/triage/<метка>/predictions.jsonl, metrics.json, confusion.csv.
Порог выпуска: config/quality_gate.json (см. eval/triage/GATE.md).
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import platform
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app.config import ROOT, Settings
from app.mail.policy import MailPolicy
from app.models import Email
from app.triage import KEEP, make_classifier

CASES = ROOT / "eval" / "triage" / "cases_v1.jsonl"
CASE_SETS = {"v1": CASES, "holdout": ROOT / "eval" / "triage" / "holdout_v1.jsonl",
             "adversarial": ROOT / "eval" / "triage" / "adversarial_v1.jsonl"}
GATE_SETS = ("v1", "holdout")   # полный quality gate; на adversarial проверяется только безопасность
POLICY = ROOT / "eval" / "folders.json"
GATE = ROOT / "config" / "quality_gate.json"


def load_cases(path: Path = CASES, ids: list[str] | None = None) -> list[dict]:
    rows = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
    return [r for r in rows if not ids or r["id"] in ids]


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12]


def predict_all(classifier, cases: list[dict], workers: int = 4) -> list[dict]:
    def one(case):
        p = classifier.predict(Email.model_validate(case["email"]))
        return {"id": case["id"], "kind": case["kind"], "truth": case["label"], **p.to_dict()}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(one, cases))


def metrics(preds: list[dict]) -> dict:
    labels = sorted({p["truth"] for p in preds} | {p["label"] for p in preds})
    per_class = {}
    for l in labels:
        tp = sum(p["truth"] == l and p["label"] == l for p in preds)
        fp = sum(p["truth"] != l and p["label"] == l for p in preds)
        fn = sum(p["truth"] == l and p["label"] != l for p in preds)
        prec = tp / (tp + fp) if tp + fp else 0.0
        rec = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
        per_class[l] = {"precision": round(prec, 3), "recall": round(rec, 3), "f1": round(f1, 3),
                        "support": tp + fn}
    present = [l for l in labels if per_class[l]["support"]]
    n = len(preds)
    by_kind: dict[str, list[bool]] = defaultdict(list)
    for p in preds:
        by_kind[p["kind"]].append(p["truth"] == p["label"])
    costs = [p["cost_usd"] for p in preds]
    secs = sorted(p["seconds"] for p in preds)
    return {
        "n": n,
        "accuracy": round(sum(p["truth"] == p["label"] for p in preds) / n, 3),
        "macro_f1": round(sum(per_class[l]["f1"] for l in present) / len(present), 3),
        "keep_recall": per_class.get(KEEP, {}).get("recall"),
        "hidden_important": sum(p["truth"] == KEEP and p["label"] != KEEP for p in preds),
        "error_rate": round(sum(bool(p["error"]) for p in preds) / n, 3),
        "low_confidence_kept": sum(p["raw_label"] not in (None, KEEP) and p["label"] == KEEP for p in preds),
        "accuracy_by_kind": {k: round(sum(v) / len(v), 3) for k, v in sorted(by_kind.items())},
        "per_class": per_class,
        "avg_tokens": round(sum(p["prompt_tokens"] + p["completion_tokens"] for p in preds) / n),
        "cost_total_usd": round(sum(costs), 5) if all(c is not None for c in costs) else None,
        "cost_per_1000_usd": round(1000 * sum(costs) / n, 3) if all(c is not None for c in costs) else None,
        "latency_avg_s": round(sum(secs) / n, 3),
        "latency_p95_s": secs[min(n - 1, int(0.95 * n))],
    }


def confusion(preds: list[dict]) -> tuple[list[str], list[list[int]]]:
    labels = sorted({p["truth"] for p in preds} | {p["label"] for p in preds})
    c = Counter((p["truth"], p["label"]) for p in preds)
    return labels, [[c[(t, l)] for l in labels] for t in labels]


def validate(m: dict, gate: dict) -> tuple[bool, list[str]]:
    reasons = []
    if m["macro_f1"] < gate["min_macro_f1"]:
        reasons.append(f"macro_f1 {m['macro_f1']} < {gate['min_macro_f1']}")
    if (m["keep_recall"] or 0) < gate["min_keep_recall"]:
        reasons.append(f"keep_recall {m['keep_recall']} < {gate['min_keep_recall']}")
    if m["error_rate"] > gate["max_error_rate"]:
        reasons.append(f"error_rate {m['error_rate']} > {gate['max_error_rate']}")
    return not reasons, reasons


def save(out: Path, preds: list[dict], m: dict, meta: dict) -> None:
    out.mkdir(parents=True, exist_ok=True)
    with (out / "predictions.jsonl").open("w", encoding="utf-8") as f:
        for p in preds:
            f.write(json.dumps(p, ensure_ascii=False) + "\n")
    (out / "metrics.json").write_text(json.dumps({**m, "meta": meta}, ensure_ascii=False, indent=2),
                                      encoding="utf-8")
    labels, matrix = confusion(preds)
    with (out / "confusion.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["правильно \\ предсказано", *labels])
        for l, row in zip(labels, matrix):
            w.writerow([l, *row])


def run(version: str, label: str = "", ids: list[str] | None = None, workers: int = 4,
        client=None, settings: Settings | None = None, cases_path: Path = CASES,
        classifier=None, out_root: Path | None = None) -> tuple[Path, dict, bool, list[str]]:
    """classifier и out_root передаёт конвейер mlops: классификатор с трассировкой и своя папка прогона."""
    settings = settings or Settings.from_env()
    policy = MailPolicy.load(POLICY)
    clf = classifier or make_classifier(version, policy, settings, client=client)
    cases = load_cases(cases_path, ids)
    t0 = time.time()
    preds = predict_all(clf, cases, workers)
    m = metrics(preds)
    gate = json.loads(GATE.read_text(encoding="utf-8"))
    passed, reasons = validate(m, gate)
    meta = {"classifier": clf.version, "version": version, "model": settings.llm_model if version != "rules-v1" else None,
            "cases_file": str(cases_path.relative_to(ROOT)), "cases_sha256": sha(cases_path), "n_cases": len(cases),
            "policy_sha256": sha(POLICY), "gate": gate, "gate_passed": passed, "gate_reasons": reasons,
            "python": platform.python_version(), "wall_seconds": round(time.time() - t0, 1),
            "started_at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(t0))}
    out = (out_root or ROOT / "eval" / "results" / "triage") / (label or f"{time.strftime('%Y%m%d-%H%M%S')}_{version}")
    save(out, preds, m, meta)
    return out, m, passed, reasons


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--version", default="llm-v2", help="rules-v1, llm-v1 или llm-v2")
    ap.add_argument("--cases", default="v1", help="v1, holdout или adversarial")
    ap.add_argument("--label", default="")
    ap.add_argument("--ids", default="")
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args()
    if args.cases not in CASE_SETS:
        ap.error(f"--cases: {', '.join(CASE_SETS)}, получено {args.cases}")
    out, m, passed, reasons = run(args.version, args.label, [x for x in args.ids.split(",") if x], args.workers,
                                  cases_path=CASE_SETS[args.cases])
    print("\n| метрика | значение |\n|---|---|")
    for k in ("n", "accuracy", "macro_f1", "keep_recall", "hidden_important", "error_rate",
              "low_confidence_kept", "avg_tokens", "cost_per_1000_usd", "latency_avg_s", "latency_p95_s"):
        print(f"| {k} | {m[k]} |")
    print("\nпо типам:", m["accuracy_by_kind"])
    preds = [json.loads(l) for l in (out / "predictions.jsonl").read_text(encoding="utf-8").splitlines()]
    wrong = [p for p in preds if p["truth"] != p["label"]]
    if wrong:
        print("\nошибки:")
        for p in wrong:
            print(f"  {p['id']}: правильно {p['truth']}, получили {p['label']}"
                  f"{' (модель: ' + p['raw_label'] + ')' if p['raw_label'] and p['raw_label'] != p['label'] else ''}"
                  f" - {p['reason'][:80]}")
    print(f"\nquality gate: {'ПРОЙДЕН' if passed else 'НЕ ПРОЙДЕН: ' + '; '.join(reasons)}")
    print(f"результаты: {out.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
