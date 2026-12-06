# mail-task-agent

ИИ-агент, который превращает письма в список задач. Принимает письмо, находит поручения
пользователю и сроки, предлагает задачи; после подтверждения пользователя сохраняет их в SQLite
и собирает план на день, неделю или месяц.

Проект курса «Разработка ИИ-агентов» (и основа итогового проекта по «Жизненному циклу ML и LLM»).

## Как устроено

```
письмо (JSON / API / IMAP только чтение)
   │
   ▼
агент (свой цикл, app/agent.py) ──► модель курса (vLLM, OpenAI-совместимый API)
   │  инструменты (app/tools.py):
   │    list_tasks, find_similar_tasks           — чтение
   │    propose_create / update / complete_task  — только предложения
   ▼
pending_actions ──► человек: approve / reject ──► tasks (SQLite) ──► план (app/planner.py)
```

Что проверяется кодом, а не просьбой в промпте:

| Риск | Защита |
|---|---|
| Выдуманный срок | модель передаёт только дословную фразу (`due_text`), дату считает `app/dates.py` от даты письма; неясный срок → `null` |
| Выдуманная задача | `source_quote` обязана дословно встречаться в письме |
| Инъекция «закрой задачу 1» | менять и закрывать можно только задачи, найденные агентом в этом запуске |
| Любое изменение | агент пишет только в `pending_actions`, в задачи — после подтверждения |
| Утечка | у агента нет инструментов отправки; IMAP открыт только на чтение |
| Зацикливание | лимит шагов `MAX_STEPS`, честное сообщение «не справился» |

Версии логики: `PROMPT_VERSION=v1` — baseline (модель сама пишет дату, без проверки id,
письмо без обёртки), `v2` — улучшенная версия со всеми проверками выше.

## Установка

```bash
# нужен Python 3.10+ (python3 --version; при необходимости: brew install python@3.12)
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # адрес модели курса, имя и адреса пользователя
```

Модель доступна в сети курса; адрес и имя модели — в `.env` (`LLM_BASE_URL`, `LLM_MODEL`).

## Запуск агента

```bash
python -m app.cli process data/emails/example.json   # покажет предложения и спросит y/N по каждому
python -m app.cli tasks
python -m app.cli plan week

# реальная почта (необязательно): последние письма по IMAP, только чтение
python -m app.cli fetch --box GMAIL -n 5 --process
```

API:

```bash
uvicorn app.api:create_app --factory --port 8000
curl -X POST localhost:8000/emails/process -H 'Content-Type: application/json' -d @data/emails/example.json
curl localhost:8000/actions/pending
curl -X POST localhost:8000/actions/1/approve
curl 'localhost:8000/plan?period=week'
```

Маршруты: `GET /health`, `GET /version`, `POST /emails/process`, `GET /actions/pending`,
`POST /actions/{id}/approve|reject`, `GET /tasks`, `GET /plan?period=day|week|month`.

Docker:

```bash
docker build -t mail-task-agent --build-arg GIT_COMMIT=$(git rev-parse --short HEAD) .
docker run --rm -p 8000:8000 --env-file .env -v "$PWD/data:/app/data" mail-task-agent
```

## Eval

`eval/cases.jsonl` — 24 синтетических письма (пользователь «Ирина Ковалёва»): явные и
относительные сроки, без срока, неоднозначный срок, несколько поручений, чужие поручения,
перенос, закрытие, дубль, цепочка Re:, 5 кейсов prompt injection. Проверка — кодом (`eval/scoring.py`).

```bash
python -m eval.run_eval --prompt v1            # baseline, 3 прогона на кейс
python -m eval.run_eval --prompt v2            # улучшенная версия
python -m eval.run_eval --ids c20,c21 --runs 1 # отдельные кейсы
```

Результаты: `eval/results/<метка>/summary.json` и `runs.jsonl` (метрики, токены, время,
версия промпта и модели, хеш набора, commit).

Метрики: доля успешных прогонов, recall/precision задач, точность сроков, число выдуманных дат,
запрещённые действия в кейсах с инъекцией, остановки по лимиту, токены, секунды, шаги.

## Классификатор писем и выпуск (курс «Жизненный цикл ML и LLM»)

Узкая модельная функция: письмо → папка, архив или «оставить во входящих» (keep).
Версии: `rules-v1` (baseline на правилах), `llm-v1` и `llm-v2` (один вызов LLM, разные промпты).

```bash
pip install -r requirements-mlops.txt                         # MLflow
python -m eval.triage.run --version llm-v2                     # разовая оценка на наборе v1
python -m mlops.pipeline run --version llm-v2                  # prepare -> evaluate -> validate -> publish
python -m mlops.pipeline status                                # что выпущено
python -m mlops.pipeline rollback                              # откат на предыдущую версию
mlflow ui --backend-store-uri sqlite:///mlflow.db              # интерфейс: http://127.0.0.1:5000
python -m mlops.check_release                                  # годен ли выпуск (без модели)
GIT_COMMIT=$(git rev-parse --short HEAD) docker compose up -d --build   # сервис на :8001
python -m mlops.smoke --url http://127.0.0.1:8001              # smoke-тест сервиса
```

Наборы, рубрика, порог выпуска и журнал экспериментов: `eval/triage/`.
Конвейер, реестр, откат, сервис и CI: `docs/mlops.md`.
Airflow (DAG `mail_triage_release`, запуск в Docker): `docs/airflow.md`.
Мониторинг сервиса по журналу запросов: `docs/monitoring.md` (`python -m mlops.monitor`).

## Тесты

```bash
python -m pytest -q     # подменная модель: сеть и ключ не нужны
```

CI (GitHub Actions): один раз перенесите файл на место —
`mkdir -p .github/workflows && mv ci/ci.yml .github/workflows/ci.yml`.

## Данные и приватность

В репозитории только синтетические письма. `.env` (пароли ящиков и настройки), база задач,
скачанные письма, журналы и трейсы — в `.gitignore`. В журнал запросов текст письма не пишется.
При работе с реальной почтой письма уходят в модель курса — корпоративную почту подключать
только после согласования.
