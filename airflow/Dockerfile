# Airflow для конвейера выпуска классификатора писем (режим standalone, база SQLite: для учебного стенда).
# Конвейер работает в отдельном окружении Python: зависимости MLflow не смешиваются с зависимостями Airflow.
ARG AIRFLOW_VERSION=3.3.2
FROM apache/airflow:${AIRFLOW_VERSION}-python3.12

USER root
RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

USER airflow
COPY --chown=airflow:0 requirements.txt requirements-mlops.txt /tmp/pipeline/
RUN python -m venv /home/airflow/pipeline-venv \
    && /home/airflow/pipeline-venv/bin/pip install --no-cache-dir \
       -r /tmp/pipeline/requirements.txt -r /tmp/pipeline/requirements-mlops.txt
