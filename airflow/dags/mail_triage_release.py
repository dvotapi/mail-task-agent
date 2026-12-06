"""Выпуск классификатора писем: prepare -> evaluate -> validate -> publish -> summary.

Каждый шаг вызывает конвейер mlops в отдельном окружении Python (PIPELINE_PYTHON),
состояние между шагами хранится в pipeline_runs/<run-id>/state.json, метрики и модели в MLflow.

Исходы запуска:
  - выпуск: все шаги зелёные, в реестре MLflow новая версия с алиасом champion;
  - выпуск заблокирован: validate и publish пропущены (skipped), кандидат не прошёл quality gate;
  - сбой: шаг evaluate повторяется до двух раз (retries), сбой первой попытки можно имитировать
    параметром simulate_failure.
Шаг summary выполняется всегда и печатает итог прогона в журнал задачи.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta

from airflow.providers.standard.operators.bash import BashOperator
from airflow.sdk import DAG, Param

PROJECT = os.environ.get("MAIL_AGENT_DIR", "/opt/project")
PYTHON = os.environ.get("PIPELINE_PYTHON", "/home/airflow/pipeline-venv/bin/python")
BLOCKED = 3   # код выхода validate, если кандидат не прошёл проверку

# id прогона конвейера из id запуска Airflow, без символов, неудобных в именах папок
RUN_ID = "airflow_{{ run_id | replace(':', '') | replace('+', '_') | replace('.', '_') }}"
PIPELINE = f"{PYTHON} -m mlops.pipeline"
# модель LLM можно сменить параметром запуска; пусто - модель из .env
MODEL_ENV = "{% if params.llm_model %}export LLM_MODEL={{ params.llm_model }} && {% endif %}"
DIRTY = "{% if params.allow_dirty %} --allow-dirty{% endif %}"
FAIL_ONCE = ("{% if params.simulate_failure and ti.try_number == 1 %}"
             "echo 'имитация сбоя: модель недоступна' && exit 1; {% endif %}")

with DAG(
    dag_id="mail_triage_release",
    description="Оценка и выпуск классификатора писем с quality gate",
    start_date=datetime(2026, 12, 1),
    schedule=None,
    catchup=False,
    max_active_runs=1,
    tags=["mlops", "mail-triage"],
    params={
        "version": Param("llm-v2", enum=["rules-v1", "llm-v1", "llm-v2"], description="версия классификатора"),
        "llm_model": Param(None, type=["null", "string"], description="модель LLM; пусто - из .env"),
        "simulate_failure": Param(False, type="boolean",
                                  description="первая попытка evaluate падает (показ повторов)"),
        "allow_dirty": Param(False, type="boolean", description="разрешить выпуск при незакоммиченных изменениях"),
    },
    default_args={"cwd": PROJECT, "retries": 0},
) as dag:
    prepare = BashOperator(
        task_id="prepare",
        bash_command=f"{PIPELINE} step prepare --run-id {RUN_ID} --version {{{{ params.version }}}}",
    )
    evaluate = BashOperator(
        task_id="evaluate",
        bash_command=f"{FAIL_ONCE}{MODEL_ENV}{PIPELINE} step evaluate --run-id {RUN_ID}",
        retries=2,
        retry_delay=timedelta(seconds=20),
        execution_timeout=timedelta(minutes=20),
    )
    validate = BashOperator(
        task_id="validate",
        bash_command=f"{PIPELINE} step validate --run-id {RUN_ID}",
        skip_on_exit_code=BLOCKED,
    )
    publish = BashOperator(
        task_id="publish",
        bash_command=f"{MODEL_ENV}{PIPELINE} step publish --run-id {RUN_ID}{DIRTY}",
    )
    summary = BashOperator(
        task_id="summary",
        bash_command=f"{PIPELINE} show --run-id {RUN_ID} && {PIPELINE} status",
        trigger_rule="all_done",
    )

    prepare >> evaluate >> validate >> publish >> summary
