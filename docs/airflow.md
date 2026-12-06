# Airflow: конвейер выпуска классификатора

DAG `mail_triage_release` (`airflow/dags/mail_triage_release.py`) запускает шаги конвейера mlops:

```
prepare -> evaluate -> validate -> publish -> summary
```

| задача | что делает | настройки |
|---|---|---|
| prepare | проверка наборов и хеши | |
| evaluate | прогон на v1 и holdout, запись в MLflow | 2 повтора через 20 с, лимит 20 мин |
| validate | quality gate и сравнение с champion | код 3 (кандидат не прошёл) -> задача skipped |
| publish | регистрация версии и алиас champion | пропускается, если validate пропущена |
| summary | итог прогона и что сейчас выпущено | выполняется всегда (`all_done`) |

Параметры запуска:

| параметр | по умолчанию | зачем |
|---|---|---|
| `version` | `llm-v2` | `rules-v1`, `llm-v1` или `llm-v2` |
| `llm_model` | пусто (модель из `.env`) | выпустить ту же версию на другой модели |
| `simulate_failure` | `false` | первая попытка evaluate падает: показ повторов |
| `allow_dirty` | `false` | выпуск при незакоммиченных изменениях |

## Запуск

Из корня репозитория, Docker Desktop должен быть запущен:

```bash
docker compose --profile airflow up -d --build airflow
docker compose logs -f airflow        # дождаться строки о запуске api-server, выход: Ctrl+C
```

Первая сборка образа занимает несколько минут. Интерфейс: http://127.0.0.1:8080 (вход не нужен,
стенд слушает только этот компьютер). Остановка: `docker compose --profile airflow down`.

Устройство стенда:

- Airflow в режиме `standalone`: планировщик, обработчик DAG и веб-интерфейс в одном контейнере,
  метаданные в SQLite. Для учебного стенда этого достаточно; для работы нужна PostgreSQL.
- Конвейер выполняется в отдельном окружении Python внутри образа: MLflow и Airflow не делят зависимости.
- Репозиторий подключён в контейнер по тому же пути, что и на Mac. Поэтому `mlflow.db`, `mlartifacts/`,
  `pipeline_runs/` и `config/release.json` общие: прогоны из Airflow видны в `mlflow ui` на хосте,
  а выпуск сразу виден сервису классификации.
- Ключ модели конвейер читает из `.env` в репозитории.

## Три запуска для отчёта

В интерфейсе: DAG `mail_triage_release` -> Trigger -> параметры -> Trigger.

1. Заблокированный выпуск: `version = rules-v1`. Ожидаемо: prepare и evaluate зелёные,
   validate и publish skipped, в журнале summary причины (keep_recall ниже порога). Бесплатно.
2. Повтор после сбоя: `version = llm-v2`, `simulate_failure = true`. Первая попытка evaluate красная
   (имитация недоступной модели), через 20 секунд вторая попытка проходит. Итог: «это уже champion»,
   новая версия не создаётся. Около $0.02.
3. Выпуск новой версии: `version = llm-v2`, `llm_model = glm-5.3-flash`. Если кандидат проходит порог,
   в реестре появляется версия 2 с алиасом champion, версия 1 становится previous. Около $0.03.
   Если GLM не проходит порог, это тоже результат: выпуск заблокирован, в работе остаётся Haiku.

Для каждого запуска полезны скриншоты: граф задач (Graph), журнал задачи summary, прогон в MLflow.

## Откат

После выпуска версии 2 (запуск 3):

```bash
python -m mlops.pipeline status
python -m mlops.pipeline rollback          # champion <- версия 1, версия 2 становится previous
docker compose restart triage-api          # сервис перечитывает config/release.json
python -m mlops.smoke --url http://127.0.0.1:8001
curl -s http://127.0.0.1:8001/version
```

В `/version` видно `registry_version: 1` и `rolled_back_from: 2`.

## Мониторинг

DAG `mail_triage_monitor` раз в час запускает `python -m mlops.monitor`. Если сработал порог,
задача `check` красная. Подробно: `docs/monitoring.md`.
