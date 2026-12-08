# Наблюдаемость

## 1. Стек и потоки данных

```mermaid
flowchart LR
    subgraph app [Приложение]
        API[api] & W[worker] & S[sync]
    end
    API & W & S -- "OTLP/HTTP: трейсы + логи" --> C[OpenTelemetry Collector]
    C -- трейсы --> T[(Tempo)]
    C -- "трейсы (OpenInference)" --> P[(Arize Phoenix)]
    C -- логи --> L[(Loki)]
    PR[(Prometheus)] -- "scrape /metrics" --> API & W & S
    PR -- scrape --> CA[cAdvisor] & C & T & L
    T -- "service graph, span metrics (remote write)" --> PR
    PR -- правила --> AM[Alertmanager]
    AM -- webhook --> API
    AM -. telegram .-> TG((Telegram))
    G[Grafana] --> PR & L & T & AM
```

| Сигнал | Откуда | Где хранится | Срок | Где смотреть |
|---|---|---|---|---|
| Метрики (продукт, агенты, LLM, инфраструктура) | `prometheus_client` в api/worker/sync, cAdvisor, Collector, Tempo metrics-generator | Prometheus TSDB (volume `prometheus-data`) | 15 дней | Grafana: 3 дашборда |
| Логи (JSON, с `trace_id`/`span_id`) | stdout + OTLP-экспорт логов Python | Loki (volume `loki-data`) | 7 дней | Grafana → Explore → Loki, панель логов на дашборде |
| Трейсы (HTTP, SQL, агенты, LLM, инструменты) | OpenTelemetry SDK + автоинструментирование FastAPI/httpx/SQLAlchemy | Tempo (volume `tempo-data`) | 7 дней | Grafana → Explore → Tempo, переход из логов по `trace_id` |
| Траектории агентов | Те же спаны с семантикой OpenInference/GenAI | Phoenix (volume `phoenix-data`) + журнал `node_runs` в Postgres | без ограничения / как данные | Phoenix UI `:6006`, панель траектории в SPA |
| Алерты | Правила Prometheus | Alertmanager + таблица `alert_events` | — | Alertmanager UI `:9093`, `GET /api/v1/alerts`, Telegram |

Почему так — ADR-013. Коротко: OTLP как единый протокол, стандартный стек для
инфраструктуры и Phoenix — LLM-нативный просмотрщик траекторий, который ставится одним
контейнером без ClickHouse.

## 2. Логи, трейсы, спаны, траектории — в чём разница

- **Лог** — отдельное событие («run finished, status=succeeded, tokens=…»). JSON с
  полями `service`, `trace_id`, `span_id`, `run_id`. Отвечает на вопрос «что случилось».
- **Спан** — одна операция с началом, длительностью, атрибутами и статусом (`llm.chat
  qwen3.5:9b`, `tool.search_apartments`, `SELECT apartments`).
- **Трейс** — дерево спанов одного запроса через все сервисы: от HTTP-запроса до SQL.
  Отвечает на вопрос «где время и где ошибка».
- **Траектория** — агентный трейс: последовательность решений агента (узлы графа →
  вызовы моделей → вызовы инструментов → вердикт валидатора) с промптами, ответами и
  токенами. В нашей системе она есть дважды: как спаны `agent.run` → `agent.<node>` →
  `llm.chat`/`tool.*` (Phoenix, Tempo) и как неизменяемый журнал `node_runs` + `llm_calls`
  в Postgres (UI, аудит, evals).

## 3. Что мониторим

### Продукт
`agent_runs_total{status}` (успех, уточнения, ошибки, отмены), `run_feedback_total{score}`
(👍/👎), `agent_intents_total{intent}`, `agent_runs_submitted_total`, p50/p95
`agent_run_duration_seconds`, `catalog_available_apartments`.

### Агентная система
`agent_node_duration_seconds{node,status}`, `agent_node_runs_total{node,status}`,
`agent_run_steps` (длина траектории), `agent_revisions` (циклы writer↔validator),
`validator_verdicts_total{verdict,source}` (код/LLM), `grounding_violations_total{kind}`
(выдуманные числа и квартиры), `agent_fallback_answers_total`,
`tool_calls_total{tool,status}`, `tool_duration_seconds{tool}`, `tool_cache_total{result}`,
`memory_facts_written_total{operation}`, `memory_retrievals_total{kind}`,
`sandbox_executions_total{status}`.

### LLM
`llm_tokens_total{role,model,kind}` (prompt/completion), `llm_request_duration_seconds`,
`llm_requests_total{status}`, `llm_cost_usd_total`, `llm_escalations_total` (fast→main),
`llm_invalid_output_total{kind}` (невалидный JSON/tool call), `eval_score{metric}`.

### Инфраструктура
CPU/RAM/сеть контейнеров (cAdvisor), `up`, `runs_queue_depth`, `runs_in_progress`,
`worker_leases_lost_total`, `worker_runs_requeued_total`, `catalog_sync_runs_total`,
`catalog_sync_last_success_timestamp_seconds`, метрики Collector/Tempo/Loki, сервисный
граф и span-метрики из Tempo. GPU (утилизация, VRAM) — профиль `gpu` с dcgm-exporter.

### Специфика мониторинга агента
1. **Стоимость недетерминирована:** один и тот же запрос может дать 4 или 9 LLM-вызовов
   (исправления, эскалации), поэтому токены и шаги считаются на Run, а не только на запрос.
2. **«Успех» ≠ HTTP 200:** Run может завершиться `succeeded`, но с шаблонным ответом
   (fallback) или после двух исправлений — это деградация качества, которую видно только
   по агентным метрикам.
3. **Галлюцинации измеримы:** `grounding_violations_total` — прямой счётчик выдуманных
   чисел/квартир в черновиках.
4. **Длинные операции:** p95 запуска — десятки секунд, поэтому бакеты гистограмм до 600 с
   и алерты на очередь.
5. **Контент в трейсах:** промпты и ответы попадают в спаны (`OTEL_CAPTURE_CONTENT`), их
   можно отключить для продакшена с персональными данными.

## 4. Алерты

Правила — `infra/prometheus/alerts.yml`: `AgentRunFailureRateHigh`, `AgentRunLatencyHigh`,
`FallbackRateHigh`, `GroundingViolationsSpike`, `NegativeFeedbackSpike`, `EvalRegression`,
`LLMErrorRateHigh`, `LLMLatencyHigh`, `ServiceDown`, `RunQueueBacklog`, `CatalogStale`,
`ContainerMemoryHigh`.

Маршрут: Prometheus → Alertmanager → webhook `POST /api/v1/alerts/webhook` (Bearer-токен
`ALERT_WEBHOOK_TOKEN`) → таблица `alert_events` → `GET /api/v1/alerts`. Telegram:
раскомментировать `telegram_configs` в `infra/alertmanager/alertmanager.yml`, положить
токен бота в `infra/alertmanager/telegram_token` и указать `chat_id`.

## 5. Где что открыть

| URL | Что |
|---|---|
| http://localhost:3000 | Grafana (admin / `GRAFANA_ADMIN_PASSWORD`), папка «DOGMA Agents» |
| http://localhost:6006 | Phoenix: проект `dogma-agents`, траектории и токены |
| http://localhost:9090 | Prometheus: targets, rules, alerts |
| http://localhost:9093 | Alertmanager |

Дашборды генерируются кодом: `python infra/grafana/build_dashboards.py`. Все
PromQL-выражения дашбордов и правил проверены парсером (`promql-parser`).

## 6. Чек-лист скриншотов для отчёта

1. «DOGMA Agents — агенты и продукт»: запуски по статусам, латентность, вердикты
   валидатора, длина траектории, логи и трейсы внизу.
2. «DOGMA Agents — LLM»: токены по моделям/ролям, латентность p50/p95, стоимость.
3. «DOGMA Agents — инфраструктура»: CPU/RAM контейнеров (в т. ч. `ollama`), очередь, GPU.
4. Tempo: трейс `agent.run` с вложенными `agent.*` → `llm.chat` → `tool.*` → SQL.
5. Phoenix: траектория одного Run с промптами и токенами.
6. Loki: логи с переходом по `trace_id` в трейс.
7. Alertmanager / `GET /api/v1/alerts`: сработавший алерт (например, остановить
   `ollama` и отправить запрос → `LLMErrorRateHigh`).
8. SPA: траектория Run (NodeRun, модели, токены, вердикт).

Скриншоты нужно снять на запущенной системе с моделями — см. README, «Ограничения».
