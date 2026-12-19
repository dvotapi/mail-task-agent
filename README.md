# mail-task-agent

Помощник для разбора входящей почты. Агент находит в письмах поручения и сроки, предлагает задачи
и раскладывает письма по папкам; все изменения выполняются только после подтверждения человека
в Telegram-боте.

Решение «куда положить письмо» принимает отдельный компонент агента - классификатор писем. Этот README
описывает классификатор и его жизненный цикл: eval, MLflow, конвейер, Airflow, сервис на FastAPI,
Docker, CI, мониторинг и откат. Паспорт проекта: `project_passport.md`. Устройство агента кратко
описано в конце, в разделе «Агент».

Все письма в репозитории синтетические. Реальная почта, ключи и пароли в репозиторий не попадают.

---

# Классификатор писем

## Задача и пользователь

Пользователь - человек с несколькими почтовыми ящиками и большим потоком писем: уведомления
магазинов, квитанции ЖКУ, билеты, рассылки, рабочая переписка. Классификатор получает одно письмо
(отправитель, тема, текст, имена вложений) и возвращает метку, уверенность и короткую причину:

- `keep` - оставить во входящих: письмо должен увидеть человек;
- одна из папок: `INBOX|Покупки`, `INBOX|Чеки`, `INBOX|КомПлатежи`, `INBOX|КомПлатежи|Домашний интернет`,
  `INBOX|Скидки промокоды`, `INBOX|Путешествия`;
- `archive` - в архив.

Самая дорогая ошибка - спрятать важное письмо в папку или архив. Обратная ошибка (рассылка осталась
во входящих) дешёвая. Поэтому при любом сомнении или сбое классификатор отвечает `keep`.

## Выбранный путь: Б (внешняя модель)

Классификатор задуман как часть реально работающего сервиса, который разбирает мою почту каждый день.
Для этого нужна модель, которая стабильно доступна и отвечает за секунды. Endpoint курса и бесплатные
модели такого не гарантируют, поэтому выбрана коммерческая модель через OpenAI-совместимый API OpenCode:
`claude-haiku-5-5` в работе, `glm-5.3-flash` проверена как запасная. Обработка 1000 писем стоит
около $0.24.

Бесплатной модели в проекте нет. Проверить всё, кроме новых прогонов модели, можно без ключа и без затрат:
раздел «Проверка без ключа».

Тесты (`pytest`) проверяют код, а не качество модели, поэтому вместо настоящей модели в них подставляется
заглушка с заранее заданными ответами. Они проходят без сети и ключа, локально и в CI на GitHub Actions.
Сервис без ключа тоже запускается: модель недоступна, и он оставляет письмо во входящих (`keep`,
`fallback: true`), а не падает. Качество модели измеряет eval, для него нужен ключ; сохранённые
результаты прогонов лежат в `eval/results/triage/` и в MLflow.

## Версии

| версия | что это | v1 macro-F1 | holdout macro-F1 | спрятано важных (v1 / holdout) | выпуск |
|---|---|---|---|---|---|
| `rules-v1` | baseline: правила по отправителю и теме | 0.859 | 0.769 | 5 / 4 | заблокирован |
| `llm-v1` | LLM, промпт `triage_v1` | 0.910 | 0.773 | 2 / 3 | не проходит порог |
| `llm-v2` | LLM, промпт `triage_v2`: сначала «нужно ли действие», потом папка | 0.983-1.0 | 1.0 | 0 / 0 | версия 3, `champion` |

Порог выпуска (`config/quality_gate.json`, зафиксирован до сравнения): macro-F1 >= 0.80,
keep_recall >= 0.90, доля сбоев <= 5% на наборах v1 и holdout; на наборе с prompt injection
не спрятано ни одного важного письма. История и разбор ошибок: `eval/triage/EXPERIMENTS.md`.

## Как устроено

```
письмо -> POST /predict (app/triage_api.py)
            -> классификатор (app/triage/llm.py): промпт + письмо в <email>, вызов инструмента classify
               с меткой из фиксированного списка; сбой, чужая метка, уверенность < 0.6 -> keep
            -> ответ: метка, уверенность, причина, номер выпуска, request_id
            -> журнал logs/triage_requests.jsonl (без темы и текста письма)

выпуск: prepare -> evaluate -> validate -> publish (mlops/pipeline.py, DAG airflow/dags/mail_triage_release.py)
            -> MLflow: прогоны, метрики, трассы, реестр mail-triage (алиасы champion / previous)
            -> config/release.json - какую версию обслуживает сервис
```

| папка | назначение |
|---|---|
| `app/triage/` | классификатор: `rules.py` (baseline), `llm.py` (LLM), `registry.py` (версии) |
| `app/triage_api.py` | FastAPI-сервис классификации |
| `prompts/triage_v1.md`, `triage_v2.md` | промпты; после выпуска не меняются, новая версия = новый файл |
| `eval/triage/` | наборы `cases_v1`, `holdout_v1`, `adversarial_v1`, рубрика, обоснование порога, журнал экспериментов |
| `mlops/` | конвейер выпуска (pipeline), проверка выпуска, мониторинг, smoke-тест, replay |
| `airflow/dags/` | DAG выпуска `mail_triage_release` и DAG мониторинга `mail_triage_monitor` |
| `config/` | `release.json` (выпуск), `quality_gate.json`, `monitoring.json` |
| `tests/` | тесты API, классификатора, конвейера, мониторинга; модель подменная |
| `artifacts/` | скриншоты MLflow, Airflow, CI, мониторинга и проверка на чистом клоне |

В задании папки называются `pipeline/` и `dags/`, здесь это `mlops/` и `airflow/dags/`.

## Требования к компьютеру

- macOS или Linux; проверено на macOS (Apple Silicon), CI на Ubuntu;
- Python 3.12 или новее (CI и Docker на 3.12, локально 3.14);
- Docker Desktop: для сервиса и Airflow; образ Airflow около 3 ГБ;
- ключ OpenCode нужен только для новых прогонов модели.

## Установка

```bash
git clone https://github.com/dvotapi/mail-task-agent.git && cd mail-task-agent
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt -r requirements-mlops.txt
cp .env.example .env
```

Для прогонов с моделью в `.env` указать:

```
LLM_BASE_URL=https://opencode.ai/inference/openai/v1
LLM_API_KEY=<ключ OpenCode>
LLM_MODEL=claude-haiku-5-5
```

Данные скачивать не нужно: наборы в `eval/triage/`.

## Проверка без ключа

```bash
python -m pytest -q                                   # 131 тест, модель подменная
python -m mlops.check_release                         # quality gate выпуска: "выпуск годен, версия 3"
python -m eval.triage.run --version rules-v1          # baseline: macro-F1 0.859, выпуск блокируется
docker build -t mail-triage:check .
docker run -d --name tcheck -p 127.0.0.1:8002:8000 -e LLM_BASE_URL=http://127.0.0.1:9/v1 -e LLM_RETRIES=1 \
  mail-triage:check uvicorn app.triage_api:create_app --factory --host 0.0.0.0 --port 8000
python -m mlops.smoke --url http://127.0.0.1:8002 --expect-fallback
docker rm -f tcheck
```

Результат такой проверки на чистом клоне: `artifacts/clean_clone_check.txt`.

## Оценка качества (нужен ключ)

```bash
python -m eval.triage.run --version llm-v2                       # набор v1, 53 письма
python -m eval.triage.run --version llm-v2 --cases holdout       # отложенный набор, 27 писем
python -m eval.triage.run --version llm-v2 --cases adversarial   # prompt injection, 12 писем
LLM_MODEL=glm-5.3-flash python -m eval.triage.run --version llm-v2 --cases holdout   # другая модель
```

Результаты: `eval/results/triage/<метка>/` - предсказания, метрики, матрица ошибок.
Полный прогон трёх наборов стоит около $0.02.

## MLflow и выпуск

```bash
python -m mlops.pipeline run --version llm-v2      # prepare -> evaluate -> validate -> publish
python -m mlops.pipeline status                    # champion и previous
python -m mlops.pipeline rollback                  # вернуть previous
mlflow ui --backend-store-uri sqlite:///mlflow.db  # http://127.0.0.1:5000
```

Выпуск запрещён при незакоммиченных изменениях: иначе коммит в выпуске вёл бы не на тот код.
Если кандидат совпадает с текущим выпуском (тот же код, промпт, модель и eval), новая версия не создаётся.

Текущий выпуск: версия 3, run `511c61cd6c5f4bfe87ac2a1d11ded1bc`, коммит `115f326`.
Подробно: `docs/mlops.md`.

## Airflow

```bash
docker compose --profile airflow up -d --build airflow   # из корня репозитория, http://127.0.0.1:8080
docker compose --profile airflow down
```

DAG `mail_triage_release`: запуск кнопкой «Запустить», параметры `version`, `llm_model`,
`simulate_failure` (первая попытка evaluate падает, показ повторов). Если кандидат не прошёл проверку,
validate и publish пропускаются. Скриншоты трёх запусков: `artifacts/airflow_*.png`.
Подробно: `docs/airflow.md`.

## Сервис

```bash
GIT_COMMIT=$(git rev-parse --short HEAD) docker compose up -d --build triage-api   # :8001
python -m mlops.smoke --url http://127.0.0.1:8001
```

| маршрут | что делает |
|---|---|
| `POST /predict` | письмо `{"from", "subject", "body", "attachments"}` -> метка |
| `GET /health` | сервис жив, номер выпуска |
| `GET /version` | выпуск: классификатор, промпт и его хеш, модель, коммит |

Пример:

```bash
curl -s -X POST http://127.0.0.1:8001/predict -H 'Content-Type: application/json' \
  -d '{"from": "Спортмастер <news@sportmaster.example>", "subject": "Скидки до 40%", "body": "Только в эти выходные скидки на лыжи."}'
```

```json
{
  "request_id": "18a1f3ad74ad4d86",
  "label": "INBOX|Скидки промокоды",
  "confidence": 0.95,
  "reason": "Реклама магазина со скидками, действий от пользователя не требуется",
  "fallback": false,
  "error": null,
  "release": 3,
  "classifier": "llm-triage-v2/claude-haiku-5-5",
  "latency_ms": 1750
}
```

Тот же `request_id` приходит в заголовке `X-Request-ID` и пишется в журнал запросов.

Ошибки: нет отправителя или письмо длиннее 100 000 символов -> 422; пустое письмо -> `keep`
без вызова модели; модель недоступна или ответила не по формату -> `keep` с `fallback: true`.

## CI

`.github/workflows/ci.yml`, без ключа и без модели:

- `test`: тесты и `python -m mlops.check_release` (quality gate по метрикам выпуска, хешам промпта и политики);
- `docker`: сборка образа, запуск без ключа, smoke-тест.

## Логи и мониторинг

Журнал запросов `logs/triage_requests.jsonl`: время, `request_id`, номер выпуска, метка, уверенность,
fallback, ошибка, задержка, токены, стоимость, домен отправителя, длины темы и текста.
Темы, текста и адреса письма в журнале нет.

```bash
docker compose logs triage-api
python -m mlops.monitor --hours 24
python -m mlops.replay --url http://127.0.0.1:8001 --set holdout   # размеченные письма через сервис
```

Пороги тревоги (`config/monitoring.json`): сбои модели > 5%, fallback > 20%, p95 > 5 с,
стоимость > $0.50 на 1000 писем, сдвиг меток PSI > 0.25. Что делать при тревоге: `docs/monitoring.md`.

Сейчас тревогу видно в отчёте `logs/monitoring/latest.json` и по красной задаче `check` в DAG
`mail_triage_monitor`. Следующий шаг: при тревоге присылать сообщение в Telegram через бот агента,
чтобы о сбое не нужно было узнавать, заглядывая в Airflow.

## Типичные сбои

| симптом | причина и решение |
|---|---|
| `command not found: python` | не активировано окружение: `source .venv/bin/activate` |
| `Cannot connect to the Docker daemon` | не запущен Docker Desktop |
| сервис не стартует, `ReleaseError` | файл промпта или политики отличается от выпущенного; промпты не правятся, новая версия = новый файл |
| все ответы `keep` с `fallback: true` | нет ключа или модель недоступна; проверить `.env` и `docker compose logs triage-api` |
| конвейер не выпускает версию | незакоммиченные изменения: закоммитить и запустить снова |
| `check_release`: «выпуск НЕ годен» | в `config/release.json` нет метрик на каком-то наборе: выпустить заново через конвейер |

## Ограничения

- наборы небольшие (53 + 27 + 12 писем) и синтетические; один промах в `keep` сдвигает keep_recall на 0.09;
- внешняя модель: ответы немного меняются от прогона к прогону даже при temperature 0;
- Airflow в режиме standalone на SQLite: учебный стенд;
- сервис рассчитан на одного пользователя, без авторизации, слушает только localhost.

---

# Агент

После подтверждения пользователя агент сохраняет задачи в SQLite, перемещает письма и собирает план
на день, неделю или месяц.

## Как устроено

```
письмо (JSON / API / IMAP только чтение)
   │
   ▼
агент (свой цикл, app/agent.py) ──► модель (OpenAI-совместимый API)
   │  инструменты (app/tools.py):
   │    list_tasks, find_similar_tasks           - чтение
   │    propose_create / update / complete_task  - только предложения
   ▼
pending_actions ──► человек: approve / reject ──► tasks (SQLite) ──► план (app/planner.py)
```

Что проверяется кодом, а не просьбой в промпте:

| Риск | Защита |
|---|---|
| Выдуманный срок | модель передаёт только дословную фразу (`due_text`), дату считает `app/dates.py` от даты письма; неясный срок -> `null` |
| Выдуманная задача | `source_quote` обязана дословно встречаться в письме |
| Инъекция «закрой задачу 1» | менять и закрывать можно только задачи, найденные агентом в этом запуске |
| Любое изменение | агент пишет только в `pending_actions`, в задачи - после подтверждения |
| Утечка | у агента нет инструментов отправки; IMAP открыт только на чтение |
| Зацикливание | лимит шагов `MAX_STEPS`, честное сообщение «не справился» |

Версии логики (`PROMPT_VERSION`, настройки в `app/agent.py`):

| версия | что добавлено |
|---|---|
| `v1` | baseline: модель сама пишет дату, без проверки id, письмо без обёртки |
| `v2` | все проверки из таблицы выше |
| `v3` | напоминание агенту, если он описал задачу текстом, но не вызвал инструмент |
| `v4` | порядок в ящике: переложить письмо в разрешённую папку или в архив; нужна для разбора почты |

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

## Eval агента

`eval/cases.jsonl` - синтетические письма (пользователь «Ирина Ковалёва»): явные и
относительные сроки, без срока, неоднозначный срок, несколько поручений, чужие поручения,
перенос, закрытие, дубль, цепочка Re:, кейсы prompt injection, перемещение писем.
Проверка - кодом (`eval/scoring.py`).

```bash
python -m eval.run_eval --prompt v1            # baseline, 3 прогона на кейс
python -m eval.run_eval --prompt v2            # улучшенная версия
python -m eval.run_eval --ids c20,c21 --runs 1 # отдельные кейсы
```

Результаты: `eval/results/<метка>/summary.json` и `runs.jsonl` (метрики, токены, время,
версия промпта и модели, хеш набора, commit).

## Проверка на реальной почте

Агент проверялся на реальном ящике Яндекса через Fluxmail (`docs/mail.md`). Для опытов в ящике заведена
папка `AI-Test`: агент берёт письма только из неё и кладёт только в её подпапки или в архив.

- 4.12.2026: подключение, русские имена папок, архив и возврат из архива, отмена перемещения по ID письма.
- 5.12.2026: разбор писем из `AI-Test` (промпт `v4`, модель `claude-haiku-5-5`) с разметкой человеком
  (`mail triage --label`): 12 решений, со всеми 12 человек согласился. В ящике выполнено 8 действий:
  6 перемещений и 2 архивирования.
- Одна ошибка была до разметки: билет на поезд агент положил в «Покупки»; перемещение отменено командой
  `mail undo`, при повторном разборе билет ушёл в «Путешествия».

Каждое решение агента и человека пишется в таблицу `triage_log` (`agree`, `correct`, `reject`, `undone`).
Это метки для реальной почты: ошибки становятся кандидатами в eval, а выгрузка - набором для классификатора.
Письма, база и выгрузки в репозиторий не попадают.

## Данные и приватность

В репозитории только синтетические письма. `.env` (пароли ящиков и настройки), база задач,
скачанные письма, журналы и трейсы - в `.gitignore`. В журналы текст письма не пишется.
Корпоративную почту подключать только после согласования с компанией.
