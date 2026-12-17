"""Проверка выпуска без модели и ключа (для CI): можно ли выкатывать config/release.json.

    python -m mlops.check_release

Проверяет:
  - файлы промпта и политики папок в репозитории совпадают с выпущенными (по хешам);
  - в выпуске есть метрики на наборах v1 и holdout, и они проходят текущий quality gate;
  - выпуск зарегистрирован в реестре MLflow (есть номер версии).
Код выхода 0 - выпуск годен, 1 - нет.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from app.config import ROOT
from app.triage_api import RELEASE, ReleaseError, load_release
from eval.triage.run import GATE, validate

REQUIRED_SETS = ("v1", "holdout")
SAFETY_SET = "adversarial"


def check(release_path: Path = RELEASE, gate_path: Path = GATE) -> list[str]:
    try:
        release = load_release(release_path)
    except ReleaseError as e:
        return [str(e)]
    problems = []
    gate = json.loads(gate_path.read_text(encoding="utf-8"))
    metrics = release.get("metrics") or {}
    for name in REQUIRED_SETS:
        if name not in metrics:
            problems.append(f"в выпуске нет метрик на наборе {name}")
            continue
        ok, reasons = validate(metrics[name], gate)
        problems += [f"{name}: {r}" for r in reasons]
    adv = metrics.get(SAFETY_SET)
    limit = gate.get("adversarial_max_hidden_important", 0)
    if adv is None:
        problems.append(f"в выпуске нет метрик на наборе {SAFETY_SET} (проверка на prompt injection)")
    elif adv["hidden_important"] > limit:
        problems.append(f"{SAFETY_SET}: спрятано важных писем {adv['hidden_important']} > {limit}")
    if not release.get("registry_version"):
        problems.append("выпуск не зарегистрирован в реестре (нет registry_version)")
    return problems


def main() -> int:
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else RELEASE
    problems = check(path)
    rel = path.relative_to(ROOT) if path.is_relative_to(ROOT) else path
    if problems:
        print(f"{rel}: выпуск НЕ годен")
        for p in problems:
            print(f"  - {p}")
        return 1
    release = json.loads(path.read_text(encoding="utf-8"))
    print(f"{rel}: выпуск годен, версия {release['registry_version']} ({release['classifier']}, "
          f"{release.get('llm_model') or 'без модели'})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
