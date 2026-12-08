# Архитектура DOGMA Agents

Мультиагентный консультант по новостройкам застройщика DOGMA. Пользователь
регистрируется, открывает чат и пишет запрос в свободной форме («подбери двушку в
Самолёте до 9 млн и посчитай ипотеку с первым взносом 20%»). Запрос превращается в
**Run** — исполнение графа агентов (LangGraph). Каждый шаг графа — **NodeRun** с
входом, выходом, моделью, токенами и задержкой. Итог проверяет агент-валидатор на
модели другого семейства. Пользователь видит ответ и траекторию запуска в реальном
времени.

Основа взята из проекта DOGMA Apartment AI Agent (парсер публичного JSON API dogma.ru,
детерминированный поиск, tool-calling агент, разбор чисел на Python). Новая система
делает из одиночного агента мультиагентную систему с памятью, роутингом моделей,
изоляцией, наблюдаемостью и evals.

Связанные документы: решения — [DECISIONS.md](DECISIONS.md), диаграммы C4 —
[C4.md](C4.md), отчёт-исследование — [REPORT.md](REPORT.md), evals —
[EVALS.md](EVALS.md), наблюдаемость — [OBSERVABILITY.md](OBSERVABILITY.md).

## 1. Слои системы

| Слой | Что делает | Где |
|---|---|---|
| Интерфейс | SPA (регистрация, чат, траектория Run, память), REST API + SSE, Swagger | `frontend/`, `backend/app/api` |
| Оркестрация | Очередь Run в Postgres, воркеры, конечные автоматы Run/NodeRun, LangGraph-граф, чекпойнты | `backend/app/orchestration` |
| Агенты | Planner, Search, Analyst, Writer, Validator, Memory — узлы графа | `backend/app/agents` |
| Верификация | Детерминированная проверка обоснованности (числа и id квартир против реестра фактов) + LLM-валидатор другого семейства + fallback-ответ из шаблона | `backend/app/agents/grounding.py`, `nodes/validator.py` |
| Модели | Роутер ролей и уровней сложности, провайдеры Ollama / OpenAI-совместимый, эмбеддинги, учёт токенов и стоимости | `backend/app/llm` |
| Инструменты | Поиск квартир, справочник ЖК, рыночная статистика, ипотечный калькулятор, сравнение, Python-песочница, память | `backend/app/tools`, `sandbox/` |
| Память | L0 рабочая (состояние графа + чекпойнты), L1 краткосрочная (сессия в Redis), L2 долгосрочная (факты о пользователе и эпизоды, pgvector, битемпоральность), L3 процедурная (скиллы и `.md`-файлы личности) | `backend/app/memory`, `agent_workspace/` |
| Данные | Парсер dogma.ru → нормализация → UPSERT в Postgres, журнал синхронизаций, версия данных | `backend/app/parser`, `backend/app/services/sync.py` |
| Наблюдаемость | OpenTelemetry (трейсы, логи) → Collector → Tempo / Loki / Phoenix; Prometheus-метрики, cAdvisor, Grafana, Alertmanager | `backend/app/core/telemetry.py`, `infra/` |
| Оценка | Офлайн-набор evals, LLM-as-a-Judge, онлайн-метрики качества каждого Run, обратная связь пользователя | `backend/app/evals` |

## 2. Структура репозитория

```text
backend/
├── app/
│   ├── main.py               # FastAPI: create_app(), lifespan, ошибки, /metrics
│   ├── worker.py             # процесс-воркер: claim → граф → финализация, reaper, heartbeat
│   ├── sync_daemon.py        # процесс периодической синхронизации каталога
│   ├── cli.py                # sync, evals, create-user, stats
│   ├── config.py             # Settings (pydantic-settings)
│   ├── exceptions.py         # доменные ошибки → единый формат API
│   ├── core/                 # security (argon2, JWT), telemetry (OTel), metrics (Prometheus), logging
│   ├── db/                   # SQLAlchemy-модели, сессии, репозитории
│   ├── parser/               # клиент dogma.ru, схемы источника, нормализация (из DOGMA)
│   ├── services/             # поиск, разрешение ЖК, объяснения, синхронизация, статистика, ипотека
│   ├── schemas/              # Pydantic-контракты API
│   ├── llm/                  # роутер ролей, провайдеры Ollama и OpenAI-совместимый, учёт токенов и цены
│   ├── memory/               # short_term (Redis), long_term (pgvector), procedural (скиллы и .md личности)
│   ├── tools/                # реестр инструментов агентов и их реализации
│   ├── agents/               # state, graph, grounding, hints, prompts, deps, nodes/*.py
│   ├── orchestration/        # fsm.py, engine.py, queue.py, events.py
│   ├── evals/                # dataset.jsonl, runner.py (система, сравнение моделей, LaaJ)
│   └── api/                  # auth, sessions, runs (+SSE), apartments, memory, alerts, health
├── migrations/               # Alembic
└── tests/                    # unit / integration (реальные Postgres+Redis)
sandbox/                      # отдельный сервис исполнения Python-кода агентом
frontend/                     # React + Vite + TypeScript
agent_workspace/              # SOUL.md, AGENTS.md, TOOLS.md, MEMORY.md, GUARDRAILS.md, skills/*.md
infra/                        # otel-collector, prometheus (+alerts), alertmanager, grafana, loki, tempo
docs/                         # архитектура, ADR, C4, отчёт, evals, наблюдаемость
docker-compose.yml            # вся система одной командой
```

## 3. Процессы (контейнеры)

| Сервис | Назначение | Сети |
|---|---|---|
| `api` | REST + SSE, аутентификация, постановка Run в очередь | `edge`, `core` |
| `worker` | Исполнение графа агентов (N воркеров × M задач) | `core` (без выхода в интернет) |
| `sync` | Периодический парсинг dogma.ru, UPSERT каталога | `core`, `egress` |
| `sandbox` | Исполнение Python-кода от агента: без сети, read-only FS, rlimits, gVisor при наличии | `sandbox` (internal) |
| `ollama` + `ollama-init` | Локальный инференс, загрузка моделей при первом старте | `core`, `egress` |
| `postgres` (pgvector) | Данные, очередь Run, долгосрочная память, чекпойнты LangGraph | `core` |
| `redis` | Краткосрочная память сессий, кэш инструментов, pub/sub событий Run | `core` |
| `migrate` | `alembic upgrade head` перед стартом api/worker | `core` |
| `frontend` | nginx со сборкой SPA, проксирует `/api` | `edge` |
| `otel-collector`, `tempo`, `loki`, `phoenix`, `prometheus`, `alertmanager`, `grafana`, `cadvisor` | Наблюдаемость | `core`, `edge` (только UI) |

`core` и `sandbox` объявлены `internal: true`: у воркера, где работают LLM-агенты,
физически нет маршрута в интернет. Это главная защита от эксфильтрации данных через
prompt injection (ADR-012).

## 4. Граф агентов

```mermaid
flowchart TD
    START((start)) --> CTX[load_context<br/>L1 сессия + L2 память + свежесть данных]
    CTX --> PL[planner<br/>fast-модель, JSON-план]
    PL -->|intent = search/compare/mortgage| SA[search_agent<br/>tool calling + hints.py]
    PL -->|intent = market/complex_info| AN[analyst<br/>ReAct, инструменты]
    PL -->|intent = smalltalk/off_topic| WR
    SA -->|clarification / contradiction| MEM
    SA -->|нужен анализ| AN
    SA -->|только выдача| WR[writer<br/>main-модель, только факты]
    AN --> WR
    WR --> VA[validator<br/>grounding + LLM другого семейства]
    VA -->|revise, попытка < 2| WR
    VA -->|approve| MEM[memory<br/>извлечение фактов, L1/L2]
    VA -->|reject после 2 попыток| FB[fallback<br/>шаблонный ответ из фактов]
    FB --> MEM
    MEM --> END((end))
```

Паттерн — **Planner/Router + конвейер специализированных агентов + Evaluator-Optimizer
(критик с циклом исправления)**. Обоснование и сравнение с альтернативами — ADR-003.

### 4.1. Агенты

| Узел | Модель (роль роутера) | Вход | Выход | Инструменты |
|---|---|---|---|---|
| `load_context` | — | сообщение, сессия, пользователь | история L1, факты L2, эпизоды, свежесть | — |
| `planner` | `fast` | сообщение + история + профиль + каталог скиллов | `Plan{intent, needs_search, needs_analysis, complexity, skills, use_profile}` | — |
| `search_agent` | `main` (или `fast` при `complexity=simple`) | сообщение, план, профиль | фильтры, результат поиска → реестр фактов | `search_apartments`, `reply_without_search` |
| `analyst` | `main` | план, найденные квартиры | расчёты → реестр фактов | `market_stats`, `mortgage_calc`, `compare_apartments`, `list_complexes`, `run_python` |
| `writer` | `main` | реестр фактов, скиллы, SOUL.md, замечания валидатора | черновик ответа со ссылками `[#id]` | — |
| `validator` | `validator` (другое семейство) | черновик, реестр фактов, запрос | `Verdict{approve/revise, issues, score}` | — |
| `fallback` | — | реестр фактов | детерминированный ответ | — |
| `memory` | `fast` + `embedding` | запрос, ответ | факты профиля (L2), реплики (L1), эпизод (L2) | — |

### 4.2. Реестр фактов (grounding ledger)

Каждый инструмент возвращает не только данные для LLM, но и **факты** — числа и
сущности с источником (`apartment:123.price = 7 450 000`, `mortgage.monthly_payment =
61 234`). Writer обязан опираться только на них. Валидатор сначала детерминированно
извлекает из черновика все числа, суммы и ссылки `[#id]` и сверяет с реестром
(нормализация «7,45 млн» = 7 450 000, допуск округления 0,5%). Несовпадение — это
`revise` без вызова LLM. LLM-валидатор проверяет то, что код проверить не может:
соответствие ответа запросу, полноту, тон и противоречия.

## 5. Схема базы данных

```mermaid
erDiagram
    USERS ||--o{ CHAT_SESSIONS : owns
    USERS ||--o{ RUNS : starts
    USERS ||--o{ MEMORY_FACTS : about
    USERS ||--o{ MEMORY_EPISODES : about
    CHAT_SESSIONS ||--o{ MESSAGES : contains
    CHAT_SESSIONS ||--o{ RUNS : contains
    RUNS ||--o{ NODE_RUNS : consists_of
    RUNS ||--o{ LLM_CALLS : spends
    NODE_RUNS ||--o{ LLM_CALLS : makes
    RUNS ||--o| RUN_FEEDBACK : rated_by
    EVAL_RUNS ||--o{ EVAL_CASES : contains

    USERS {
        uuid id PK
        citext email UK
        text password_hash "argon2id"
        text display_name
        timestamptz created_at
    }
    CHAT_SESSIONS {
        uuid id PK
        uuid user_id FK
        text title
        text summary "свёртка старых реплик (L1)"
        timestamptz created_at
        timestamptz updated_at
    }
    MESSAGES {
        bigint id PK
        uuid session_id FK
        uuid run_id FK "nullable"
        text role "user | assistant"
        text content
        jsonb payload "квартиры, фильтры, статус"
        timestamptz created_at
    }
    RUNS {
        uuid id PK
        uuid user_id FK
        uuid session_id FK
        text status "queued|running|succeeded|needs_input|failed|cancelled"
        text input
        jsonb result
        text error_code
        text error_message
        int attempt
        int max_attempts
        text lease_owner
        timestamptz lease_expires_at
        bool cancel_requested
        text trace_id "OTel"
        int total_tokens
        numeric cost_usd
        timestamptz created_at
        timestamptz started_at
        timestamptz finished_at
    }
    NODE_RUNS {
        uuid id PK
        uuid run_id FK
        text node "planner|search_agent|..."
        int seq "порядок в траектории"
        int attempt
        text status "running|succeeded|failed|cancelled"
        jsonb input
        jsonb output
        text error
        text model
        int prompt_tokens
        int completion_tokens
        int latency_ms
        text span_id
        timestamptz started_at
        timestamptz finished_at
    }
    LLM_CALLS {
        bigint id PK
        uuid run_id FK
        uuid node_run_id FK
        text role "fast|main|validator|judge|embedding"
        text provider
        text model
        int prompt_tokens
        int completion_tokens
        int latency_ms
        numeric cost_usd
        bool ok
        text error
        timestamptz created_at
    }
    RUN_FEEDBACK {
        uuid run_id PK
        smallint score "-1 | 1"
        text comment
        timestamptz created_at
    }
    MEMORY_FACTS {
        uuid id PK
        uuid user_id FK
        text key "budget_max, preferred_city, family..."
        text value
        text statement "естественный язык"
        vector embedding "1024"
        real confidence
        uuid source_run_id
        timestamptz valid_from
        timestamptz invalid_at "null = актуален"
        uuid superseded_by
        timestamptz last_used_at
        int use_count
    }
    MEMORY_EPISODES {
        uuid id PK
        uuid user_id FK
        uuid session_id FK
        uuid run_id FK
        text summary
        vector embedding "1024"
        timestamptz created_at
    }
    APARTMENTS {
        bigint id PK
        text external_id UK
        int city_id
        text city
        int complex_id
        text complex_name
        text complex_name_normalized
        text building
        text address
        bigint price
        bigint old_price
        bigint price_per_square_meter
        numeric area "10,2"
        int rooms
        int floor
        text status "available|unavailable"
        text url
        text layout_url
        date completion_date
        timestamptz last_seen_at
        timestamptz updated_at
    }
    SYNC_RUNS {
        bigint id PK
        text status "running|success|partial|failed"
        int fetched
        int created
        int updated
        int marked_unavailable
        text errors
        timestamptz started_at
        timestamptz finished_at
    }
    ALERT_EVENTS {
        bigint id PK
        text fingerprint
        text name
        text severity
        text status "firing|resolved"
        jsonb labels
        jsonb annotations
        timestamptz starts_at
        timestamptz received_at
    }
    EVAL_RUNS {
        uuid id PK
        text dataset
        jsonb models
        jsonb metrics
        timestamptz created_at
    }
    EVAL_CASES {
        bigint id PK
        uuid eval_run_id FK
        text case_id
        bool passed
        jsonb scores
        jsonb output
    }
```

Чекпойнты LangGraph (`checkpoints`, `checkpoint_blobs`, `checkpoint_writes`)
создаёт `AsyncPostgresSaver.setup()` в той же базе; `thread_id = run.id`.

### 5.1. Индексы и ограничения

| Объект | Зачем |
|---|---|
| `ix_runs_claim (status, created_at) WHERE status = 'queued'` | Быстрый claim очереди `FOR UPDATE SKIP LOCKED` |
| `ix_runs_lease (lease_expires_at) WHERE status = 'running'` | Reaper просроченных аренд |
| `uq_runs_active_session (session_id) WHERE status IN ('queued','running')` | Не больше одного активного Run на сессию: порядок реплик и согласованность памяти L1 |
| `uq_node_runs (run_id, seq)` | Упорядоченная траектория без дублей |
| `ix_memory_facts_active (user_id, key) WHERE invalid_at IS NULL` + `UNIQUE` | Ровно один актуальный факт на ключ |
| `ix_memory_facts_embedding` HNSW `vector_cosine_ops` | Семантический поиск по памяти |
| `ix_memory_episodes_embedding` HNSW | Поиск похожих прошлых диалогов |
| `ix_apartments_search (status, complex_name_normalized, rooms, price)` и др. | Из DOGMA: основные шаблоны поиска |
| `ix_llm_calls_created (created_at)` | Агрегаты токенов/стоимости |

## 6. Конечные автоматы

### 6.1. Run

```mermaid
stateDiagram-v2
    [*] --> queued: POST /runs
    queued --> running: claim (SKIP LOCKED, аренда)
    queued --> cancelled: cancel до старта
    running --> succeeded: граф завершён, ответ одобрен или fallback
    running --> needs_input: агент запросил уточнение / противоречие
    running --> failed: ошибка без повтора / попытки исчерпаны / дедлайн
    running --> cancelled: cancel_requested замечен между узлами
    running --> queued: аренда истекла (воркер умер), attempt < max_attempts
    succeeded --> [*]
    needs_input --> [*]
    failed --> [*]
    cancelled --> [*]
```

`needs_input` — терминальное состояние Run; ответ пользователя создаёт новый Run в той
же сессии, и он получает уточнение через память L1.

Переходы выполняет только `orchestration/fsm.py`: таблица допустимых переходов +
`UPDATE runs SET status = :to ... WHERE id = :id AND status = :from [AND lease_owner = :me]`.
Если затронуто 0 строк, переход отклонён (`IllegalTransition` или `LeaseLost`). Поэтому
два процесса не могут финализировать один Run, а воркер, потерявший аренду, не
перезапишет результат нового владельца.

### 6.2. NodeRun

```mermaid
stateDiagram-v2
    [*] --> running: узел начал исполнение
    running --> succeeded: узел вернул обновление состояния
    running --> failed: исключение / таймаут узла / аренда потеряна
    running --> cancelled: Run отменён
    failed --> [*]
    succeeded --> [*]
    cancelled --> [*]
```

Повтор узла — **новая** запись NodeRun с `attempt + 1`, а не переход назад: траектория
остаётся неизменяемым журналом. Повторяются только транзиентные ошибки (LLM
недоступна, таймаут) — до `NODE_MAX_ATTEMPTS` с backoff. Повторная генерация writer
после `revise` валидатора — это тоже новая запись (`writer`, `attempt=2`).

При возобновлении Run после смерти воркера незавершённый NodeRun прежнего владельца
переводится в `failed` с ошибкой `worker_lost`, а граф продолжает с последнего
чекпойнта LangGraph: уже выполненные узлы не повторяются.

## 7. Последовательности

### 7.1. От запроса до ответа

```mermaid
sequenceDiagram
    autonumber
    participant UI as SPA
    participant API as api
    participant PG as Postgres
    participant R as Redis
    participant W as worker
    participant G as LangGraph
    participant L as Ollama
    participant S as sandbox

    UI->>API: POST /api/v1/sessions/{sid}/runs {message}
    API->>PG: INSERT messages(user), INSERT runs(status=queued)
    API-->>UI: 202 {run_id}
    UI->>API: GET /api/v1/runs/{id}/events (SSE)
    API->>R: SUBSCRIBE run:{id}
    W->>PG: claim: UPDATE ... WHERE id = (SELECT ... FOR UPDATE SKIP LOCKED)
    W->>G: ainvoke(state, thread_id=run_id)
    loop каждый узел
        G->>PG: INSERT node_runs(running)
        G->>R: PUBLISH node.started
        G->>L: chat(model по роли)
        opt analyst: run_python
            G->>S: POST /execute (код + данные)
            S-->>G: stdout / результат / ошибка
        end
        G->>PG: UPDATE node_runs(succeeded, tokens, latency), checkpoint
        G->>R: PUBLISH node.finished
    end
    R-->>API: события
    API-->>UI: SSE node.* / run.finished
    W->>PG: UPDATE runs(succeeded, result) WHERE lease_owner = me
    W->>PG: INSERT messages(assistant)
```

### 7.2. Проверка валидатором

```mermaid
sequenceDiagram
    participant WR as writer (qwen)
    participant GR as grounding.py
    participant VA as validator (gemma)
    participant FB as fallback

    WR->>GR: черновик + реестр фактов
    GR->>GR: извлечь числа, суммы, [#id]; сверить с фактами
    alt есть несовпадения
        GR-->>WR: revise: «7,9 млн нет в фактах, квартиры 77 нет в выдаче»
    else числа сходятся
        GR->>VA: запрос, факты, черновик → JSON-вердикт
        VA-->>GR: approve | revise(issues)
        alt revise и попыток < 2
            GR-->>WR: замечания
        else revise и попытки исчерпаны
            GR->>FB: шаблонный ответ только из фактов
        end
    end
```

### 7.3. Синхронизация каталога и актуальность кэша

```mermaid
sequenceDiagram
    participant D as sync daemon
    participant PG as Postgres
    participant SRC as service.dogma.ru
    participant R as Redis

    loop каждые SYNC_INTERVAL_MINUTES
        D->>PG: pg_try_advisory_lock(sync)
        alt блокировка занята
            D->>D: пропустить цикл
        else
            D->>SRC: config/all + objects/filter (пагинация, ретраи, rate limit)
            D->>PG: UPSERT по городу, снятие лотов при полном сборе
            D->>PG: sync_runs(success|partial|failed)
            D->>R: INCR catalog:version
        end
    end
    Note over R: ключ кэша инструмента = hash(args) + catalog:version → старые записи не читаются
```

## 8. Память

| Слой | Что хранит | Хранилище | Время жизни | Как поддерживается актуальность |
|---|---|---|---|---|
| L0 рабочая | Состояние графа текущего Run (план, фильтры, факты, черновики) | память процесса + чекпойнты Postgres | Run | Пересоздаётся на каждый Run; чекпойнты нужны только для возобновления |
| L1 краткосрочная | Последние `SHORT_TERM_WINDOW` реплик сессии + свёртка более старых | Redis (кэш, TTL) ← `messages` (источник истины) | сессия, TTL 24 ч | При промахе Redis восстанавливается из Postgres; при превышении окна старые реплики сворачиваются fast-моделью в `chat_sessions.summary` |
| L2 долгосрочная: семантическая | Факты о пользователе: бюджет, город, состав семьи, предпочтения по ЖК/этажу | Postgres + pgvector | бессрочно | Битемпоральная модель (как в Graphiti): новый факт с тем же ключом не перезаписывает старый, а закрывает его (`invalid_at`, `superseded_by`). Факты с низкой уверенностью и давно не используемые (`last_used_at`) теряют вес при ранжировании. Пользователь видит и удаляет факты в UI |
| L2 долгосрочная: эпизодическая | Краткие итоги прошлых Run («искал двушку в Самолёте до 9 млн, понравилась #123») | Postgres + pgvector | 180 дней | Поиск: косинусная близость × затухание по возрасту; старше срока удаляются при синхронизации |
| L3 процедурная | Скиллы (`agent_workspace/skills/*.md`), личность и правила (`SOUL.md`, `GUARDRAILS.md`, ...) | файлы в образе (read-only) | версия образа | Меняются только через git и ревью; planner видит только описания, полный текст скилла загружается выбранному агенту (progressive disclosure) |
| Знания о мире | Каталог квартир | Postgres `apartments` | до следующей синхронизации | Демон синхронизации; ответы содержат `data_freshness`; кэш инструментов привязан к `catalog:version` |

Поиск в L2 гибридный: точные ключи профиля (без эмбеддингов) + векторный поиск по
формулировкам и эпизодам + рекенсия. Почему не «просто RAG» — ADR-007.

## 9. Роутинг моделей

| Роль | Модель по умолчанию | Семейство | Для чего |
|---|---|---|---|
| `fast` | `qwen3.5:2b` | Qwen (Alibaba) | План, свёртка истории, извлечение фактов памяти, простые запросы |
| `main` | `qwen3.5:9b` (Q4_K_M) | Qwen (Alibaba) | Tool calling в search/analyst, генерация ответа |
| `validator` | `gemma4:e4b-it-qat` | Gemma (Google) | Проверка ответа — другое семейство, чтобы ошибки генератора не коррелировали с ошибками проверяющего |
| `judge` | `gemma4:e4b-it-qat` | Gemma (Google) | LLM-as-a-Judge в офлайн-evals |
| `embedding` | `bge-m3` | BAAI | Векторы памяти, 1024 измерения |

Правила роутинга (`llm/router.py`):
1. Роль узла определяет базовую модель.
2. `planner` оценивает `complexity`. Для `simple` (один явный фильтр, справка) search_agent
   использует `fast`: это дешевле и быстрее.
3. Эскалация: если `fast` вернул невалидный tool call после ремонтной попытки, тот же шаг
   повторяется на `main`.
4. Каждой роли можно задать провайдера (`ollama` или любой OpenAI-совместимый API) через
   env. Например, валидатор в облаке, всё остальное локально.
5. На каждого провайдера стоит семафор (`LLM_MAX_CONCURRENCY`), который защищает Ollama
   от перегрузки при многих воркерах.

## 10. Конкурентность

- **API** асинхронный (FastAPI + asyncpg); долгих операций в обработчиках нет — Run
  только ставится в очередь. SSE читает Redis pub/sub; если подписка оборвалась, клиент
  догружает состояние через `GET /runs/{id}`.
- **Очередь** — таблица `runs`. Claim выполняется одним запросом:
  `UPDATE runs SET status='running', lease_owner=:me, lease_expires_at=now()+:lease,
  attempt=attempt+1 WHERE id = (SELECT id FROM runs WHERE status='queued' ORDER BY created_at
  FOR UPDATE SKIP LOCKED LIMIT 1) RETURNING *`. Конкурирующие воркеры не блокируют друг
  друга и не берут одну задачу дважды. Пробуждение — `LISTEN runs_queued` (триггер
  `NOTIFY` на INSERT) с поллингом раз в `WORKER_POLL_INTERVAL` как страховкой.
- **Воркер** держит до `WORKER_CONCURRENCY` Run одновременно (asyncio-задачи). Для каждого
  Run работает heartbeat: продлевает аренду каждые `LEASE/3`. Если продлить не удалось,
  аренда потеряна: задача отменяется и ничего не записывает.
- **Reaper** (в каждом воркере, раз в `LEASE` секунд) переводит Run с истёкшей арендой в
  `queued` (если `attempt < max_attempts`) или в `failed (lease_expired)`. Гонку двух
  reaper'ов исключает условный `UPDATE ... WHERE status='running' AND lease_expires_at < now()`.
- **Идемпотентность возобновления:** узлы, у которых есть внешние эффекты (`memory` пишет
  в L2), используют upsert по `(source_run_id, key)`, поэтому повтор после сбоя не создаёт
  дублей. Остальные инструменты только читают.
- **Один активный Run на сессию** — частичный уникальный индекс. Второй запрос в ту же
  сессию получает `409 run_in_progress`.
- **Отмена:** `POST /runs/{id}/cancel` ставит `cancel_requested`. Обёртка узла проверяет
  флаг перед каждым узлом, Run и текущий NodeRun переходят в `cancelled`.
- **Дедлайны:** на узел — `NODE_TIMEOUT_SECONDS`, на Run — `RUN_TIMEOUT_SECONDS`
  (`asyncio.timeout`).
- **Синхронизация каталога** защищена `pg_try_advisory_lock`: два демона или ручной запуск
  CLI не пишут одновременно.
- **Парсер** (из DOGMA): `asyncio.Semaphore(PARSER_CONCURRENCY)` + общий rate limiter с
  реакцией на 429.

## 11. Изоляция

```mermaid
flowchart LR
    subgraph edge [сеть edge]
        FE[frontend] --- API[api]
        GF[grafana]
    end
    subgraph core [сеть core, internal]
        API --- PG[(postgres)]
        API --- RD[(redis)]
        WK[worker] --- PG
        WK --- RD
        WK --- OL[ollama]
        SY[sync]
    end
    subgraph sbx [сеть sandbox, internal]
        WK --- SB[sandbox<br/>gVisor/runc, read-only, no-new-privileges]
    end
    subgraph egress [сеть egress]
        SY --> NET((dogma.ru))
        OL --> REG((registry.ollama.ai))
    end
```

Уровни защиты (подробно — ADR-012 и REPORT §5):
1. **Сеть:** агентам выход в интернет не нужен — у воркера и песочницы его нет.
2. **Контейнеры:** non-root, `read_only`, `cap_drop: [ALL]`, `no-new-privileges`,
   лимиты CPU/памяти/pids, tmpfs для `/tmp`.
3. **Песочница кода:** отдельный сервис, исполнение в подпроцессе с `RLIMIT_CPU`,
   `RLIMIT_AS`, `RLIMIT_NOFILE`, таймаутом, AST-фильтром импортов и пустым окружением.
   Рантайм контейнера задаётся `SANDBOX_RUNTIME` (`runsc` = gVisor, если установлен).
4. **Целевой продакшен:** Kubernetes + Agent Sandbox (gVisor/Kata) для песочницы,
   NetworkPolicy вместо docker-сетей. Compose — среда разработки и демо (ADR-011).

## 12. Наблюдаемость (кратко)

Каждый Run — корневой спан `run`; каждый NodeRun — дочерний спан `agent.<node>`; каждый
вызов модели — спан `llm.chat` с атрибутами GenAI/OpenInference (модель, токены, роль,
промпт и ответ в усечённом виде); инструменты — `tool.<name>`. `trace_id` пишется в `runs`
и в каждую строку лога, поэтому из UI можно перейти в Grafana Tempo и Phoenix. Метрики:
`agent_runs_total{status}`, `agent_run_duration_seconds`, `agent_node_duration_seconds{node}`,
`llm_tokens_total{model,role,kind}`, `llm_request_duration_seconds{model}`,
`llm_cost_usd_total`, `validator_verdicts_total{verdict}`, `grounding_violations_total`,
`tool_calls_total{tool,status}`, `runs_queue_depth`, `run_feedback_total{score}` и
инфраструктурные метрики cAdvisor. Подробно — [OBSERVABILITY.md](OBSERVABILITY.md).

## 13. Обработка ошибок

| Ситуация | Поведение |
|---|---|
| LLM недоступна / таймаут | Повтор узла с backoff до `NODE_MAX_ATTEMPTS`, затем Run `failed (llm_unavailable)` |
| Невалидный tool call | Одна ремонтная попытка с текстом ошибки, затем эскалация `fast → main`, затем `failed (llm_invalid_response)` |
| Невалидный JSON плана/вердикта | Ремонтная попытка; затем planner использует план по умолчанию (поиск), валидатор — решение grounding-проверки |
| Ошибка песочницы | Возвращается аналитику как результат инструмента (агент может исправить код), лимит 3 вызова |
| Неоднозначный ЖК | Run `needs_input` с вариантами |
| Воркер умер | Reaper → `queued` → возобновление с чекпойнта |
| Отмена | `cancelled` |
| Ошибка API | Единый формат `{"error": {"code", "message", "details"}}` (из DOGMA) |

## 14. Ограничения архитектуры

- Postgres выполняет роль очереди: этого достаточно для сотен Run в минуту. Для
  большего масштаба нужен брокер (Redis Streams/NATS), и интерфейс `orchestration/queue.py`
  это позволяет.
- Модели по умолчанию рассчитаны на машину с ~16 ГБ RAM/VRAM. Конфигурация «lite» — в
  `.env.example`.
- gVisor в Docker Desktop на Windows недоступен «из коробки»: там песочница работает на
  `runc` с жёсткими лимитами, а сильная изоляция — целевая конфигурация для Linux/K8s.
