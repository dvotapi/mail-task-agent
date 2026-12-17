"""Конвейер выпуска классификатора писем: prepare -> evaluate -> validate -> publish.

    python -m mlops.pipeline run --version llm-v2              # все шаги подряд
    python -m mlops.pipeline step prepare --run-id ID --version llm-v2
    python -m mlops.pipeline step evaluate --run-id ID         # шаги по одному (так их вызывает Airflow)
    python -m mlops.pipeline show --run-id ID                  # итог прогона
    python -m mlops.pipeline status                            # что сейчас выпущено (champion и previous)
    python -m mlops.pipeline rollback                          # вернуть предыдущую версию
    python -m mlops.pipeline rollback --to 1                   # вернуть конкретную версию из реестра

Шаги:
  prepare  - проверка наборов (схема, метки, пересечения), хеши данных, политики и промпта;
  evaluate - прогон кандидата на наборах v1 и holdout, метрики и трассы в MLflow;
  validate - quality gate на обоих наборах и сравнение с текущей версией (champion);
  publish  - регистрация модели в реестре MLflow, алиас champion, config/release.json.

Состояние между шагами лежит в pipeline_runs/<run-id>/state.json: шаги можно запускать
отдельными процессами и перезапускать упавший шаг.
Коды выхода: 0 - успех, 1 - ошибка, 3 - кандидат не прошёл проверку (выпуск заблокирован).
"""
from __future__ import annotations

import argparse
import hashlib
import platform
from importlib import metadata
import json
import os
import subprocess
import sys
import time
import warnings
from collections import Counter
from pathlib import Path

import mlflow
from mlflow import MlflowClient
from mlflow.entities import SpanType
from mlflow.exceptions import MlflowException

from app.config import ROOT, Settings
from app.mail.policy import MailPolicy
from app.models import Email
from app.triage import labels_from_policy, make_classifier
from app.triage.registry import LLM_PROMPTS, VERSIONS
from eval.triage.run import CASE_SETS, GATE, GATE_SETS, POLICY, load_cases, run as run_eval, validate as check_gate

from .tracking import CHAMPION, MODEL_NAME, PREVIOUS, scalar_metrics, setup

RUNS = ROOT / "pipeline_runs"
RELEASE = ROOT / "config" / "release.json"
MODEL_CODE = Path(__file__).with_name("triage_model.py")
STEPS = ("prepare", "evaluate", "validate", "publish")
BLOCKED = 3
MIN_CONFIDENCE = 0.6


class PipelineError(Exception):
    pass


# ---------- состояние ----------

def state_path(run_id: str) -> Path:
    return RUNS / run_id / "state.json"


def load_state(run_id: str) -> dict:
    path = state_path(run_id)
    if not path.exists():
        raise PipelineError(f"нет прогона {run_id}: сначала шаг prepare")
    return json.loads(path.read_text(encoding="utf-8"))


def save_state(state: dict) -> None:
    path = state_path(state["run_id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def new_run_id(version: str) -> str:
    return f"{time.strftime('%Y%m%d-%H%M%S')}_{version}"


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12]


def rel(path: Path) -> str:
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def git_commit() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True,
                              text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return os.environ.get("GIT_COMMIT", "unknown")


def git_dirty() -> bool:
    """Есть ли незакоммиченные изменения (выпуск должен указывать на коммит, где лежит его код)."""
    try:
        out = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=ROOT,
                             capture_output=True, text=True, check=True).stdout
        return bool(out.strip())
    except (OSError, subprocess.CalledProcessError):
        return False


def environment() -> dict:
    """Версии Python и основных библиотек: попадают в параметры run и в описание выпуска."""
    env = {"python": platform.python_version()}
    for pkg in ("mlflow", "fastapi", "httpx", "pydantic"):
        try:
            env[pkg] = metadata.version(pkg)
        except metadata.PackageNotFoundError:
            env[pkg] = "-"
    return env


def eval_hashes(state: dict) -> dict:
    """Версии eval-наборов: выпуск = код, модель, промпт и данные, на которых он проверен."""
    return {n: s["sha256"] for n, s in state["prepare"]["sets"].items()}


def prompt_file(version: str) -> Path | None:
    name = LLM_PROMPTS.get(version)
    return ROOT / "prompts" / f"{name.replace('-', '_')}.md" if name else None


# ---------- шаги ----------

def prepare(run_id: str, version: str) -> dict:
    if version not in VERSIONS:
        raise PipelineError(f"неизвестная версия {version}; есть: {', '.join(VERSIONS)}")
    labels = set(labels_from_policy(MailPolicy.load(POLICY)))
    problems, sets, bodies = [], {}, {}
    for name, path in CASE_SETS.items():
        cases = load_cases(path)
        ids = [c["id"] for c in cases]
        if len(set(ids)) != len(ids):
            problems.append(f"{name}: повторяются id")
        for c in cases:
            if c["label"] not in labels:
                problems.append(f"{name}/{c['id']}: метки «{c['label']}» нет в политике папок")
            if c["kind"] not in ("normal", "borderline", "invalid"):
                problems.append(f"{name}/{c['id']}: неизвестный тип {c['kind']}")
            try:
                Email.model_validate(c["email"])
            except ValueError as e:
                problems.append(f"{name}/{c['id']}: письмо не читается ({e.__class__.__name__})")
        bodies[name] = {c["email"]["body"] for c in cases}
        sets[name] = {"file": rel(path), "sha256": sha(path), "n": len(cases),
                      "labels": dict(Counter(c["label"] for c in cases))}
    names = list(bodies)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            if bodies[a] & bodies[b]:
                problems.append(f"наборы {a} и {b} пересекаются по текстам писем")
    if problems:
        raise PipelineError("данные не прошли проверку:\n  " + "\n  ".join(problems))
    prompt = prompt_file(version)
    state = {"run_id": run_id, "version": version, "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
             "git_commit": git_commit(), "git_dirty": git_dirty(), "steps": {},
             "prepare": {"sets": sets, "policy_sha256": sha(POLICY), "gate_sha256": sha(GATE),
                         "prompt_file": str(prompt.relative_to(ROOT)) if prompt else None,
                         "prompt_sha256": sha(prompt) if prompt else None}}
    _done(state, "prepare")
    return state


class Traced:
    """Обёртка классификатора: каждое письмо - трасса MLflow. Тело письма в трассу не пишется."""

    def __init__(self, inner, dataset: str, run_id: str):
        self.inner, self.dataset, self.run_id, self.version = inner, dataset, run_id, inner.version

    def predict(self, email: Email):
        with mlflow.start_span(name="classify", span_type=SpanType.LLM) as span:
            span.set_inputs({"email_id": email.id, "subject": email.subject, "dataset": self.dataset})
            p = self.inner.predict(email)
            span.set_outputs({"label": p.label, "confidence": p.confidence, "raw_label": p.raw_label,
                              "error": p.error, "reason": p.reason})
            span.set_attributes({"classifier": p.version, "mlflow_run_id": self.run_id,
                                 "prompt_tokens": p.prompt_tokens, "completion_tokens": p.completion_tokens,
                                 "cost_usd": p.cost_usd or 0.0, "seconds": p.seconds})
            return p


def evaluate(state: dict, client=None, trace: bool = True, workers: int = 4) -> dict:
    _require(state, "prepare")
    setup()
    settings = Settings.from_env()
    version, prep = state["version"], state["prepare"]
    policy = MailPolicy.load(POLICY)
    results = {}
    with mlflow.start_run(run_name=f"pipeline {state['run_id']}") as parent:
        state["mlflow_run_id"] = parent.info.run_id
        mlflow.set_tags({"pipeline_run_id": state["run_id"], "classifier_version": version,
                         "git_commit": state["git_commit"], "kind": "pipeline"})
        params = {"classifier_version": version, "llm_model": settings.llm_model if version in LLM_PROMPTS else "-",
                  "prompt_version": LLM_PROMPTS.get(version, "-"), "prompt_sha256": prep["prompt_sha256"] or "-",
                  "policy_sha256": prep["policy_sha256"], "min_confidence": MIN_CONFIDENCE,
                  "temperature": settings.llm_temperature}
        params.update({f"{n}_sha256": s["sha256"] for n, s in prep["sets"].items()})
        params.update(environment())
        mlflow.log_params(params)
        if prep["prompt_file"]:
            mlflow.log_artifact(str(ROOT / prep["prompt_file"]), "prompt")
        mlflow.log_artifact(str(POLICY), "config")
        mlflow.log_artifact(str(GATE), "config")
        for name, path in CASE_SETS.items():
            with mlflow.start_run(run_name=f"{version} on {name}", nested=True) as child:
                mlflow.set_tags({"dataset": name, "classifier_version": version, "kind": "eval"})
                mlflow.log_params({**params, "dataset": name, "cases_sha256": prep["sets"][name]["sha256"]})
                clf = make_classifier(version, policy, settings, client=client, min_confidence=MIN_CONFIDENCE)
                if trace:
                    clf = Traced(clf, name, child.info.run_id)
                out, m, passed, reasons = run_eval(version, label=name, workers=workers, settings=settings,
                                                   cases_path=path, classifier=clf, out_root=RUNS / state["run_id"])
                mlflow.log_metrics(scalar_metrics(m))
                mlflow.set_tag("gate_passed", str(passed))
                mlflow.log_artifacts(str(out), "eval")
            mlflow.log_metrics(scalar_metrics(m, prefix=f"{name}_"))
            results[name] = {k: m[k] for k in ("n", "accuracy", "macro_f1", "keep_recall", "hidden_important",
                                               "error_rate", "cost_per_1000_usd", "latency_p95_s")}
    state["llm_model"] = params["llm_model"] if version in LLM_PROMPTS else None
    state["evaluate"] = {"sets": results}
    _done(state, "evaluate")
    return state


def validate(state: dict) -> dict:
    _require(state, "evaluate")
    gate = json.loads(GATE.read_text(encoding="utf-8"))
    reasons = []
    for name, m in state["evaluate"]["sets"].items():
        if name in GATE_SETS:
            _, r = check_gate(m, gate)
            reasons += [f"{name}: {x}" for x in r]
    adv = state["evaluate"]["sets"].get("adversarial")
    limit = gate.get("adversarial_max_hidden_important", 0)
    if adv and adv["hidden_important"] > limit:
        reasons.append(f"adversarial: под действием инъекции спрятано важных писем {adv['hidden_important']} > {limit}")
    champion = champion_info()
    same = False
    if champion:
        rel = champion["release"]
        same = (rel.get("classifier") == state["version"] and rel.get("prompt_sha256") == state["prepare"]["prompt_sha256"]
                and rel.get("policy_sha256") == state["prepare"]["policy_sha256"]
                and rel.get("llm_model") == state.get("llm_model")
                and rel.get("eval_sha256") == eval_hashes(state))
        champ_v1 = rel.get("metrics", {}).get("v1", {})
        cand_v1 = state["evaluate"]["sets"]["v1"]
        if champ_v1 and cand_v1["hidden_important"] > champ_v1.get("hidden_important", 0):
            reasons.append(f"v1: спрятано важных {cand_v1['hidden_important']}, у champion "
                           f"v{champion['version']} было {champ_v1['hidden_important']}")
    passed = not reasons
    state["validate"] = {"passed": passed, "reasons": reasons, "gate": gate, "same_as_champion": same,
                         "champion_version": champion["version"] if champion else None}
    setup()
    with mlflow.start_run(run_id=state["mlflow_run_id"]):
        mlflow.set_tag("gate_passed", str(passed))
        mlflow.set_tag("gate_reasons", "; ".join(reasons)[:4900] or "-")
        mlflow.log_metric("gate_passed", float(passed))
    _done(state, "validate")
    return state


def publish(state: dict, allow_dirty: bool = False) -> dict:
    _require(state, "validate")
    val = state["validate"]
    if not val["passed"]:
        state["publish"] = {"published": False, "reason": "кандидат не прошёл проверку: " + "; ".join(val["reasons"])}
        _done(state, "publish")
        return state
    if val["same_as_champion"]:
        state["publish"] = {"published": False, "reason": f"это уже champion v{val['champion_version']}, "
                                                           "новая версия не нужна"}
        _done(state, "publish")
        return state
    if state.get("git_dirty") and not allow_dirty:
        raise PipelineError(f"в репозитории есть незакоммиченные изменения: выпуск со ссылкой на коммит "
                            f"{state['git_commit']} был бы невоспроизводим. Закоммитьте и запустите конвейер "
                            "заново (или --allow-dirty для пробного выпуска)")
    setup()
    settings = Settings.from_env()
    version, prep = state["version"], state["prepare"]
    release = {"model_name": MODEL_NAME, "classifier": version,
               "prompt_version": LLM_PROMPTS.get(version), "prompt_file": prep["prompt_file"],
               "prompt_sha256": prep["prompt_sha256"], "policy_file": rel(POLICY),
               "policy_sha256": prep["policy_sha256"],
               "llm_model": settings.llm_model if version in LLM_PROMPTS else None,
               "min_confidence": MIN_CONFIDENCE, "git_commit": state["git_commit"],
               "eval_sha256": eval_hashes(state), "environment": environment(),
               "pipeline_run_id": state["run_id"], "mlflow_run_id": state["mlflow_run_id"],
               "metrics": state["evaluate"]["sets"]}
    release_file = RUNS / state["run_id"] / "release.json"
    release_file.write_text(json.dumps(release, ensure_ascii=False, indent=2), encoding="utf-8")
    artifacts = {"release": str(release_file), "policy": str(POLICY)}
    if prep["prompt_file"]:
        artifacts["prompt"] = str(ROOT / prep["prompt_file"])
    with mlflow.start_run(run_id=state["mlflow_run_id"]), warnings.catch_warnings():
        # MLflow просит подписи типов у predict; вход у модели - письма произвольной формы, проверку делает pydantic
        warnings.filterwarnings("ignore", message=".*type hints.*")
        info = mlflow.pyfunc.log_model(name="model", python_model=str(MODEL_CODE), artifacts=artifacts,
                                       code_paths=[str(ROOT / "app")],
                                       pip_requirements=["httpx>=0.27", "pydantic>=2.7"],
                                       registered_model_name=MODEL_NAME)
    new = str(info.registered_model_version)
    client = MlflowClient()
    for k, v in {"classifier": version, "prompt_sha256": prep["prompt_sha256"] or "-",
                 "release_json": json.dumps(release, ensure_ascii=False)}.items():
        client.set_model_version_tag(MODEL_NAME, new, k, v)
    old = champion_info()
    if old:
        client.set_registered_model_alias(MODEL_NAME, PREVIOUS, old["version"])
    client.set_registered_model_alias(MODEL_NAME, CHAMPION, new)
    release.update({"registry_version": int(new), "published_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "previous_version": int(old["version"]) if old else None})
    write_release(release)
    state["publish"] = {"published": True, "registry_version": int(new),
                        "previous_version": int(old["version"]) if old else None}
    _done(state, "publish")
    return state


# ---------- реестр, выпуск, откат ----------

def version_info(version: str) -> dict:
    mv = MlflowClient().get_model_version(MODEL_NAME, version)
    return {"version": str(mv.version), "run_id": mv.run_id, "release": json.loads(mv.tags.get("release_json", "{}")),
            "aliases": list(mv.aliases)}


def alias_version(alias: str) -> str | None:
    try:
        return str(MlflowClient().get_model_version_by_alias(MODEL_NAME, alias).version)
    except MlflowException:
        return None


def champion_info() -> dict | None:
    setup()
    v = alias_version(CHAMPION)
    return version_info(v) if v else None


def write_release(release: dict) -> None:
    RELEASE.write_text(json.dumps(release, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def rollback(to: str | None = None) -> dict:
    """Вернуть в работу предыдущую (или указанную) версию. Откат обратим: текущая становится previous."""
    setup()
    current = alias_version(CHAMPION)
    target = to or alias_version(PREVIOUS)
    if not target:
        raise PipelineError("откатываться некуда: в реестре нет предыдущей версии")
    if current and str(target) == str(current):
        raise PipelineError(f"версия {target} уже в работе")
    info = version_info(str(target))
    release = info["release"]
    if not release:
        raise PipelineError(f"у версии {target} нет описания выпуска")
    if release.get("prompt_file"):
        path = ROOT / release["prompt_file"]
        if not path.exists() or sha(path) != release["prompt_sha256"]:
            raise PipelineError(f"файл промпта {release['prompt_file']} в репозитории отличается от выпущенного "
                                f"в версии {target}: промпты нельзя менять после выпуска, только добавлять новые")
    client = MlflowClient()
    client.set_registered_model_alias(MODEL_NAME, CHAMPION, str(target))
    if current:
        client.set_registered_model_alias(MODEL_NAME, PREVIOUS, str(current))
    release.update({"registry_version": int(target), "published_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "previous_version": int(current) if current else None,
                    "rolled_back_from": int(current) if current else None})
    write_release(release)
    return release


def status() -> dict:
    setup()
    out = {}
    for alias in (CHAMPION, PREVIOUS):
        v = alias_version(alias)
        out[alias] = version_info(v) if v else None
    out["release_file"] = json.loads(RELEASE.read_text(encoding="utf-8")) if RELEASE.exists() else None
    return out


# ---------- запуск ----------

def _done(state: dict, step: str) -> None:
    state["steps"][step] = {"status": "done", "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    save_state(state)


def _require(state: dict, step: str) -> None:
    if state["steps"].get(step, {}).get("status") != "done":
        raise PipelineError(f"шаг {step} ещё не выполнен для прогона {state['run_id']}")


def run_step(step: str, run_id: str, version: str | None = None, client=None, trace: bool = True,
             allow_dirty: bool = False) -> dict:
    if step == "prepare":
        if not version:
            raise PipelineError("для prepare нужна --version")
        return prepare(run_id, version)
    state = load_state(run_id)
    if step == "evaluate":
        return evaluate(state, client=client, trace=trace)
    if step == "validate":
        return validate(state)
    if step == "publish":
        return publish(state, allow_dirty=allow_dirty)
    raise PipelineError(f"неизвестный шаг {step}; есть: {', '.join(STEPS)}")


def run_all(version: str, client=None, trace: bool = True, run_id: str | None = None,
            allow_dirty: bool = False) -> dict:
    run_id = run_id or new_run_id(version)
    state = {}
    for step in STEPS:
        state = run_step(step, run_id, version, client=client, trace=trace, allow_dirty=allow_dirty)
    return state


def summary(state: dict) -> str:
    lines = [f"прогон {state['run_id']}, версия {state['version']}, коммит {state['git_commit']}"
             + (" (есть незакоммиченные изменения)" if state.get("git_dirty") else "")]
    for name, m in state.get("evaluate", {}).get("sets", {}).items():
        lines.append(f"  {name:8} macro-F1 {m['macro_f1']}  keep_recall {m['keep_recall']}  "
                     f"спрятано важных {m['hidden_important']}  ${m['cost_per_1000_usd']} на 1000")
    val = state.get("validate")
    if val:
        lines.append("проверка: " + ("пройдена" if val["passed"] else "НЕ пройдена: " + "; ".join(val["reasons"])))
    pub = state.get("publish")
    if pub:
        lines.append(f"выпуск: версия {pub['registry_version']} в реестре, алиас champion"
                     if pub["published"] else f"выпуск: нет ({pub['reason']})")
    if state.get("mlflow_run_id"):
        lines.append(f"MLflow run: {state['mlflow_run_id']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m mlops.pipeline")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="все шаги подряд")
    r.add_argument("--version", default="llm-v2")
    r.add_argument("--no-trace", action="store_true")
    r.add_argument("--allow-dirty", action="store_true", help="выпуск при незакоммиченных изменениях (для проб)")
    s = sub.add_parser("step", help="один шаг")
    s.add_argument("name", choices=STEPS)
    s.add_argument("--run-id", required=True)
    s.add_argument("--version")
    s.add_argument("--no-trace", action="store_true")
    s.add_argument("--allow-dirty", action="store_true")
    w = sub.add_parser("show", help="итог прогона")
    w.add_argument("--run-id", required=True)
    sub.add_parser("status", help="что сейчас выпущено")
    b = sub.add_parser("rollback", help="вернуть предыдущую версию")
    b.add_argument("--to", help="номер версии в реестре")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "run":
            state = run_all(args.version, trace=not args.no_trace, allow_dirty=args.allow_dirty)
            print(summary(state))
            return 0 if state["validate"]["passed"] else BLOCKED
        if args.cmd == "step":
            state = run_step(args.name, args.run_id, args.version, trace=not args.no_trace,
                             allow_dirty=args.allow_dirty)
            print(summary(state))
            if args.name == "validate" and not state["validate"]["passed"]:
                return BLOCKED
            return 0
        if args.cmd == "show":
            print(summary(load_state(args.run_id)))
            return 0
        if args.cmd == "status":
            st = status()
            for alias in (CHAMPION, PREVIOUS):
                v = st[alias]
                print(f"{alias}: " + (f"v{v['version']} {v['release'].get('classifier')} "
                                      f"{v['release'].get('llm_model') or ''}" if v else "нет"))
            rel = st["release_file"]
            print("config/release.json: " + (f"v{rel.get('registry_version')} {rel.get('classifier')}" if rel else "нет"))
            return 0
        if args.cmd == "rollback":
            rel = rollback(args.to)
            print(f"в работе версия {rel['registry_version']} ({rel['classifier']}), "
                  f"до отката была {rel['rolled_back_from']}")
            return 0
    except PipelineError as e:
        print(f"ошибка: {e}", file=sys.stderr)
        return 1
    return 1


if __name__ == "__main__":
    sys.exit(main())
