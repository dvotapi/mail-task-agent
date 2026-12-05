# Выпуск классификатора писем: MLflow, конвейер, откат

## Что выпускается

Модель - классификатор писем `письмо → папка / archive / keep`. Версия модели - это
сочетание кода классификатора, промпта, политики папок, модели LLM и порога уверенности.
Всё это фиксируется при выпуске:

| что | где фиксируется |
|---|---|
| код | `git_commit` в run и в `config/release.json` |
| промпт | файл `prompts/triage_vN.md`, хеш, копия в артефактах модели |
| политика папок | хеш, копия в артефактах модели |
| модель LLM, порог уверенности | параметры run и `release.json` |
| данные оценки | хеши наборов v1 и holdout в параметрах run |
| порог выпуска | `config/quality_gate.json`, копия в артефактах run |

Промпты после выпуска не меняются: улучшение - это новый файл (`triage_v3.md`) и новая версия.
Откат это проверяет: если файл промпта отличается от выпущенного, откат отказывается работать.

## Конвейер

```
prepare  ->  evaluate  ->  validate  ->  publish
```

| шаг | что делает | когда падает |
|---|---|---|
| prepare | проверяет наборы (схема, метки есть в политике, id без повторов, v1 и holdout не пересекаются), считает хеши | битые данные, код выхода 1 |
| evaluate | прогоняет кандидата на v1 и holdout, пишет в MLflow параметры, метрики, артефакты и трассы | сбой модели или хранилища, код 1 |
| validate | quality gate на обоих наборах; кандидат не должен прятать больше важных писем, чем текущая версия | кандидат хуже порога, код 3 |
| publish | регистрирует модель в реестре MLflow, ставит алиас `champion`, прежнюю версию помечает `previous`, пишет `config/release.json` | |

Если кандидат совпадает с текущей версией (тот же классификатор, промпт и политика), новая версия
не создаётся.

```bash
python -m mlops.pipeline run --version llm-v2                        # все шаги
python -m mlops.pipeline step prepare --run-id R1 --version llm-v2   # по одному шагу (Airflow)
python -m mlops.pipeline step evaluate --run-id R1
python -m mlops.pipeline step validate --run-id R1
python -m mlops.pipeline step publish --run-id R1
```

Состояние между шагами: `pipeline_runs/<run-id>/state.json`. Шаг можно перезапустить,
не повторяя предыдущие.

## MLflow

Хранилище по умолчанию локальное: `mlflow.db` и `mlartifacts/` в корне репозитория (в git не попадают).
Другое хранилище: переменные `MLFLOW_TRACKING_URI` и `MLFLOW_ARTIFACT_ROOT`.

```bash
mlflow ui --backend-store-uri sqlite:///mlflow.db     # http://127.0.0.1:5000
```

Что видно в интерфейсе:

- эксперимент `mail-triage`: на каждый прогон конвейера родительский run и два вложенных
  (`on v1`, `on holdout`) с метриками, F1 по каждой папке, точностью по типам писем,
  стоимостью и задержкой; артефакты: предсказания, матрица ошибок, промпт, политика, порог;
- вкладка Traces: трасса на каждое письмо (тема, метка, уверенность, токены, стоимость).
  Тело письма в трассы не пишется;
- Models → `mail-triage`: версии с алиасами `champion` и `previous`, у каждой тег `release_json`.

## Откат

```bash
python -m mlops.pipeline status            # champion и previous
python -m mlops.pipeline rollback          # champion <- previous
python -m mlops.pipeline rollback --to 1   # конкретная версия
```

Откат переставляет алиас `champion` и переписывает `config/release.json`. Откат обратим:
версия, которая была в работе, становится `previous`. Сервис классификации (FastAPI, следующий этап)
читает `config/release.json` при запуске, поэтому после отката его нужно перезапустить.

Загрузить выпущенную модель напрямую из реестра:

```python
import mlflow
model = mlflow.pyfunc.load_model("models:/mail-triage@champion")   # ключ LLM берётся из .env
model.predict([{"id": "1", "date": "2026-12-05T10:00:00", "from": "OZON <noreply@ozon.ru>",
                "subject": "Заказ доставлен", "body": "Заказ в пункте выдачи"}])
```
