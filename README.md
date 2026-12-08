# DOGMA Agents

Мультиагентный консультант по новостройкам застройщика [DOGMA](https://dogma.ru). Вы
пишете «подбери двушку в Самолёте до 9 млн и посчитай ипотеку с взносом 20%», а команда
агентов (LangGraph) понимает запрос, ищет реальные квартиры в каталоге, считает,
пишет ответ и проверяет его моделью другого семейства. Каждый шаг виден как траектория
с моделями, токенами и задержками, а система целиком покрыта метриками, логами, трейсами
и алертами.

Проект вырос из [DOGMA Apartment AI Agent](https://github.com/Danila393/Dogma_Chatbot):
оттуда взяты парсер dogma.ru, детерминированный поиск, разбор чисел на Python и
tool-calling агент. Здесь он стал одним из шести агентов.

```mermaid
flowchart LR
    U[Web UI] --> API[FastAPI] --> Q[(Postgres: очередь Run)]
    Q --> W[Worker · LangGraph]
    W --> P[planner · qwen3.5:2b] --> S[search · qwen3.5:9b] --> A[analyst · ReAct] --> WR[writer] --> V[validator · gemma4]
    V -- revise --> WR
    V --> M[memory · L1/L2]
    W --> O[(Ollama)]
    W --> SB[sandbox]
    W -. OTLP .-> OBS[Collector → Tempo · Loki · Phoenix]
    PR[Prometheus] -. scrape .-> W
```

## Документация

| Документ | Содержание |
|---|---|
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Модули, схема БД, граф агентов, конечные автоматы Run/NodeRun, конкурентность, память, изоляция |
| [docs/DECISIONS.md](docs/DECISIONS.md) | ADR: что выбрано и почему, трактовка неоднозначностей задания |
| [docs/C4.md](docs/C4.md) | 7 диаграмм C4 + sequence-диаграммы; PNG/SVG в `docs/diagrams/` |
| [docs/REPORT.md](docs/REPORT.md) | Отчёт-исследование по всем пунктам задания и ответы на вопросы |
| [docs/EVALS.md](docs/EVALS.md) | Методика оценки, метрики, золотой набор, LaaJ |
| [docs/OBSERVABILITY.md](docs/OBSERVABILITY.md) | Стек наблюдаемости, метрики, алерты, чек-лист скриншотов |
| [agent_workspace/](agent_workspace) | SOUL.md, AGENTS.md, TOOLS.md, MEMORY.md, GUARDRAILS.md и 9 скиллов |

## Быстрый старт

Нужен Docker с Compose v2.24+ и ~25 ГБ свободного места (образы + модели ~17 ГБ),
рекомендуется 16 ГБ RAM. Для 8 ГБ — профиль «lite» в `.env.example`.

```bash
cp .env.example .env      # необязательно: у всех переменных есть значения по умолчанию
docker compose up --build
```

При первом запуске `ollama-init` скачивает модели (`qwen3.5:2b`, `qwen3.5:9b`,
`gemma4:e4b-it-qat`, `bge-m3`). Пока он не закончит, воркер не стартует. Прогресс:
`docker compose logs -f ollama-init`. Демон `sync` при пустой базе сразу собирает
каталог с dogma.ru (около 1,5 минуты).

| Сервис | Адрес |
|---|---|
| Веб-интерфейс | http://localhost:8080 |
| API + Swagger | http://localhost:8000/docs |
| Grafana (admin / admin) | http://localhost:3000 → папка «DOGMA Agents» |
| Phoenix (траектории LLM) | http://localhost:6006 |
| Prometheus / Alertmanager | http://localhost:9090 / http://localhost:9093 |

Варианты:
- **Ollama уже установлена на компьютере** (например, Ollama для Windows с GPU):
  `docker compose -f docker-compose.yml -f docker-compose.host-ollama.yml up --build`.
- **NVIDIA GPU в контейнере + метрики GPU:** `-f docker-compose.gpu.yml`.
- **Облачная модель для роли** (например, валидатор): см. `.env.example`.
- **gVisor для песочницы** (Linux): `SANDBOX_RUNTIME=runsc`.

## Демо-сценарий

1. http://localhost:8080 → «Регистрация» (имя, email, пароль с буквами и цифрами).
2. Нажмите пример «Найди студию в ЖК Самолёт до 7 млн, от 30 квадратов». Справа
   появится траектория: контекст → планировщик → поиск → автор → валидатор → память,
   с моделью, токенами и временем каждого шага.
3. «Подбери двушку до 12 млн и посчитай ипотеку с первым взносом 20% на 20 лет»
   включит аналитика с `mortgage_calc`.
4. «Квартиры в Парке» → уточнение со списком ЖК (статус `needs_input`).
5. «Мой бюджет 9 млн, у нас двое детей», затем в новом диалоге «подбери что-нибудь под
   мой бюджет» → факты из долгосрочной памяти (вкладка «Память», там их можно удалить).
6. Поставьте 👍/👎, откройте «Трейс в Grafana» и Phoenix.
7. Алерт: `docker compose stop ollama`, отправьте запрос → через несколько минут
   `LLMErrorRateHigh` во вкладке «Алерты» и в Alertmanager.

То же через API: `POST /api/v1/auth/register` → `POST /api/v1/sessions` →
`POST /api/v1/sessions/{id}/runs` → `GET /api/v1/runs/{id}` или SSE
`GET /api/v1/runs/{id}/events`.

Оценка качества: `make eval` и `make eval-models` (отчёты в `reports/`), см. EVALS.md.

## Стек

Python 3.12 · FastAPI · LangGraph (+ AsyncPostgresSaver) · SQLAlchemy 2 async / asyncpg ·
PostgreSQL 16 + pgvector · Redis 7 · Alembic · Pydantic v2 · httpx · OpenAI SDK · Ollama ·
argon2 + JWT · OpenTelemetry · Prometheus client · React 18 + Vite + TypeScript · nginx ·
OTel Collector · Tempo · Loki · Arize Phoenix · Prometheus · Alertmanager · Grafana ·
cAdvisor · uv · ruff · mypy (strict) · pytest · vitest · ESLint.

## Разработка и тесты

```bash
# backend: нужны Postgres 16 + pgvector и Redis (TEST_DATABASE_URL / TEST_REDIS_URL)
cd backend && uv sync && uv run ruff check . && uv run mypy app && uv run pytest
cd sandbox && uv sync && uv run pytest
cd frontend && npm ci && npm run lint && npm run typecheck && npm test
make check   # всё сразу
```

Интеграционные тесты работают на настоящих Postgres и Redis: очередь с `SKIP LOCKED`,
аренды и reaper, `LISTEN/NOTIFY`, битемпоральная память на pgvector, кэш с версией
каталога, полный граф агентов с чекпойнтами (включая возобновление после «падения»
воркера посреди узла), SSE, трейсы. LLM в тестах — сценарный тестовый двойник протокола
провайдера. Итог: 313 тестов backend (покрытие ~88%), 16 тестов песочницы, 6 тестов
фронтенда. CI — `.github/workflows/ci.yml`.

## Структура

```text
backend/        FastAPI, worker, sync-демон, агенты, память, инструменты, evals, миграции, тесты
sandbox/        изолированный сервис исполнения Python-кода
frontend/       React SPA + nginx
agent_workspace SOUL/AGENTS/TOOLS/MEMORY/GUARDRAILS.md и skills/*.md
infra/          OTel Collector, Prometheus (+правила), Alertmanager, Loki, Tempo, Grafana (дашборды кодом)
docs/           архитектура, ADR, C4, отчёт, evals, наблюдаемость, диаграммы
```

## Ограничения

Честный список того, что не сделано или не проверено.

**Проверка `docker compose up --build` с нуля.** Сделана не полностью. В среде
разработки прокси закрывал Docker Hub, registry.ollama.ai и Hugging Face, поэтому
официальные образы и веса моделей скачать было нельзя. Что проверено:
- `docker compose config` для основного файла и обоих override;
- образы `backend` и `sandbox` собраны по этим Dockerfile, но на локальной замене
  базового образа: Ubuntu 24.04 с Python 3.12 под тегом `python:3.12-slim`;
- в hardened-режиме (`--read-only`, `cap_drop ALL`, `no-new-privileges`) запущены
  контейнеры `migrate`, `api`, `worker` и `sandbox`;
- через эти контейнеры пройден путь «регистрация → диалог → Run → SSE-траектория →
  сообщение в чате» с ожидаемой ошибкой `llm_unavailable`, потому что моделей нет;
- SPA собрана и отдана через nginx с этим `nginx.conf`, проверена в headless Chrome;
- песочница исполняет код и отклоняет запрещённый.

Что не запускалось: образы `node`/`nginx-unprivileged`, `ollama`, `pgvector`,
`redis`, Grafana-стек и Phoenix в составе compose.

**Ответы реальных LLM.** Граф агентов и все его ветки проверены на сценарном двойнике
LLM, а не на Qwen/Gemma. Поэтому:
- нет цифр в таблицах сравнения моделей и офлайн-eval (REPORT §2.3) — их даёт
  `make eval-models` / `make eval` на машине с моделями;
- промпты не настраивались по живым ответам моделей;
- длительности, токены и доля исправлений на реальных моделях не измерены.

**Скриншоты наблюдаемости для отчёта** не сделаны: нужна работающая система с моделями
(чек-лист — OBSERVABILITY.md §6).

**Конфигурации наблюдаемости.** OTel Collector, Tempo, Loki, Prometheus и Alertmanager
проверены как YAML. Все PromQL-выражения (68) прошли парсер `promql-parser`. Запустить
сами бинарники в среде разработки было нельзя, поэтому ошибки уровня «неизвестное поле
конфигурации» проявятся только при старте compose. Дашборды Grafana сгенерированы кодом
и в живой Grafana не открывались.

**Каталог dogma.ru.** Из среды разработки он недоступен. Парсер покрыт тестами на
фикстурах формата источника (из DOGMA), реальная синхронизация в этом проекте не
запускалась.

**Изоляция.** На Windows/Docker Desktop песочница работает на `runc` с жёсткими
лимитами. gVisor (`runsc`) и Kata — целевая конфигурация для Linux/Kubernetes,
манифесты Kubernetes не написаны.

**Мелкое:**
- нет refresh-токенов и rate limiting API;
- Telegram для алертов включается вручную (OBSERVABILITY.md §4);
- нет e2e-тестов фронтенда, только ручной прогон в headless Chrome;
- `ollama` и `phoenix` в compose идут с тегом `latest`: свежая сборка Ollama нужна для
  Qwen3.5/Gemma 4, конкретный тег для Phoenix не проверялся;
- модели по умолчанию рассчитаны на ~16 ГБ RAM; на CPU без GPU один Run может занимать
  минуты.
