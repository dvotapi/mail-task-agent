"""Подключение к MLflow: где лежат runs, реестр моделей и артефакты.

По умолчанию всё локально: база mlflow.db и папка mlartifacts/ в корне репозитория (обе в .gitignore).
Другое хранилище задаётся переменными MLFLOW_TRACKING_URI и MLFLOW_ARTIFACT_ROOT,
например при запуске из Airflow в Docker.

Интерфейс MLflow:  mlflow ui --backend-store-uri sqlite:///mlflow.db
"""
from __future__ import annotations

import os
from pathlib import Path

import mlflow

from app.config import ROOT

EXPERIMENT = "mail-triage"
MODEL_NAME = "mail-triage"
CHAMPION, PREVIOUS = "champion", "previous"


def tracking_uri() -> str:
    return os.environ.get("MLFLOW_TRACKING_URI") or f"sqlite:///{ROOT / 'mlflow.db'}"


def setup(experiment: str = EXPERIMENT) -> str:
    """Указать хранилище и эксперимент. Возвращает id эксперимента."""
    mlflow.set_tracking_uri(tracking_uri())
    exp = mlflow.get_experiment_by_name(experiment)
    if exp is None:
        root = Path(os.environ.get("MLFLOW_ARTIFACT_ROOT") or ROOT / "mlartifacts")
        exp_id = mlflow.create_experiment(experiment, artifact_location=root.resolve().as_uri())
    else:
        exp_id = exp.experiment_id
    mlflow.set_experiment(experiment_id=exp_id)
    return exp_id


def scalar_metrics(m: dict, prefix: str = "") -> dict[str, float]:
    """Числовые метрики прогона eval в формате MLflow (без None, «|» в метках папок заменён на «/»)."""
    out = {}
    for k, v in m.items():
        if isinstance(v, bool) or v is None:
            continue
        if isinstance(v, (int, float)):
            out[f"{prefix}{k}"] = float(v)
    for label, row in (m.get("per_class") or {}).items():
        out[f"{prefix}f1/{label.replace('|', '/')}"] = float(row["f1"])
    for kind, v in (m.get("accuracy_by_kind") or {}).items():
        out[f"{prefix}accuracy/{kind}"] = float(v)
    return out
