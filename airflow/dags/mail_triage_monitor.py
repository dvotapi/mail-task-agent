"""Мониторинг сервиса классификации: раз в час проверка журнала запросов по порогам.

Задача check падает (красная), если сработал порог: так тревога видна в Airflow,
а история проверок копится в logs/monitoring/history.jsonl. Новый DAG по умолчанию на паузе:
включите переключатель, чтобы проверки шли по расписанию.
"""
from __future__ import annotations

import os
from datetime import datetime

from airflow.providers.standard.operators.bash import BashOperator
from airflow.sdk import DAG

PROJECT = os.environ.get("MAIL_AGENT_DIR", "/opt/project")
PYTHON = os.environ.get("PIPELINE_PYTHON", "/home/airflow/pipeline-venv/bin/python")

with DAG(
    dag_id="mail_triage_monitor",
    description="Мониторинг сервиса классификации писем по журналу запросов",
    start_date=datetime(2026, 12, 1),
    schedule="@hourly",
    catchup=False,
    max_active_runs=1,
    tags=["mlops", "mail-triage", "monitoring"],
    default_args={"cwd": PROJECT, "retries": 0},
) as dag:
    BashOperator(task_id="check", bash_command=f"{PYTHON} -m mlops.monitor")
