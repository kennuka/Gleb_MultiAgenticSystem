"""Generate Grafana dashboards (JSON) from compact panel specs.

    python infra/grafana/build_dashboards.py

Keeping dashboards as code makes them reviewable; the JSON files are committed so that
Grafana provisions them without running this script.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

OUT = Path(__file__).with_name("dashboards")
PROM = {"type": "prometheus", "uid": "prometheus"}
LOKI = {"type": "loki", "uid": "loki"}
TEMPO = {"type": "tempo", "uid": "tempo"}


class Board:
    def __init__(self, uid: str, title: str, description: str) -> None:
        self.uid, self.title, self.description = uid, title, description
        self.panels: list[dict[str, Any]] = []
        self.y = 0
        self.x = 0
        self.row_height = 0
        self.next_id = 1

    def row(self, title: str) -> None:
        self._newline()
        self.panels.append(
            {"type": "row", "title": title, "id": self._id(), "collapsed": False,
             "gridPos": {"h": 1, "w": 24, "x": 0, "y": self.y}, "panels": []}
        )
        self.y += 1

    def _newline(self) -> None:
        if self.x:
            self.y += self.row_height
            self.x = 0
            self.row_height = 0

    def _id(self) -> int:
        self.next_id += 1
        return self.next_id

    def _place(self, w: int, h: int) -> dict[str, int]:
        if self.x + w > 24:
            self._newline()
        pos = {"h": h, "w": w, "x": self.x, "y": self.y}
        self.x += w
        self.row_height = max(self.row_height, h)
        return pos

    def add(self, panel: dict[str, Any], w: int, h: int) -> None:
        panel["id"] = self._id()
        panel["gridPos"] = self._place(w, h)
        self.panels.append(panel)

    def stat(self, title: str, expr: str, unit: str = "short", w: int = 4, decimals: int | None = None,
             thresholds: list[tuple[str, float | None]] | None = None, description: str = "") -> None:
        steps = [{"color": c, "value": v} for c, v in (thresholds or [("green", None)])]
        self.add(
            {"type": "stat", "title": title, "description": description, "datasource": PROM,
             "targets": [{"refId": "A", "expr": expr, "datasource": PROM}],
             "fieldConfig": {"defaults": {"unit": unit, "decimals": decimals,
                                          "thresholds": {"mode": "absolute", "steps": steps}},
                             "overrides": []},
             "options": {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                         "colorMode": "value", "graphMode": "area", "textMode": "auto"}},
            w, 4,
        )

    def ts(self, title: str, exprs: list[tuple[str, str]], unit: str = "short", w: int = 12, h: int = 8,
           stack: bool = False, description: str = "") -> None:
        self.add(
            {"type": "timeseries", "title": title, "description": description, "datasource": PROM,
             "targets": [{"refId": chr(65 + i), "expr": e, "legendFormat": legend, "datasource": PROM}
                         for i, (e, legend) in enumerate(exprs)],
             "fieldConfig": {"defaults": {"unit": unit, "custom": {
                 "lineWidth": 2, "fillOpacity": 15 if stack else 5,
                 "stacking": {"mode": "normal" if stack else "none", "group": "A"}}}, "overrides": []},
             "options": {"legend": {"displayMode": "table", "placement": "bottom", "calcs": ["lastNotNull", "max"]},
                         "tooltip": {"mode": "multi", "sort": "desc"}}},
            w, h,
        )

    def table(self, title: str, expr: str, w: int = 12, h: int = 8) -> None:
        self.add(
            {"type": "table", "title": title, "datasource": PROM,
             "targets": [{"refId": "A", "expr": expr, "format": "table", "instant": True, "datasource": PROM}],
             "transformations": [{"id": "organize", "options": {"excludeByName": {"Time": True}}}]},
            w, h,
        )

    def logs(self, title: str, expr: str, w: int = 24, h: int = 10) -> None:
        self.add(
            {"type": "logs", "title": title, "datasource": LOKI,
             "targets": [{"refId": "A", "expr": expr, "datasource": LOKI}],
             "options": {"showTime": True, "wrapLogMessage": True, "enableLogDetails": True,
                         "sortOrder": "Descending"}},
            w, h,
        )

    def traces(self, title: str, query: str, w: int = 24, h: int = 10) -> None:
        self.add(
            {"type": "table", "title": title, "datasource": TEMPO,
             "targets": [{"refId": "A", "queryType": "traceql", "query": query, "limit": 20,
                          "tableType": "traces", "datasource": TEMPO}]},
            w, h,
        )

    def dump(self) -> dict[str, Any]:
        return {
            "uid": self.uid, "title": self.title, "description": self.description,
            "tags": ["dogma-agents"], "timezone": "browser", "schemaVersion": 39, "version": 1,
            "refresh": "30s", "time": {"from": "now-6h", "to": "now"}, "editable": True,
            "panels": self.panels, "templating": {"list": []}, "annotations": {"list": []},
        }


def overview() -> Board:
    b = Board("dogma-agent-overview", "DOGMA Agents — агенты и продукт",
              "Продуктовые и агентные метрики: запуски, качество, траектории, память, evals")
    b.row("Продукт")
    b.stat("Запусков за 24 ч", 'sum(increase(agent_runs_total[24h]))', decimals=0)
    b.stat("Успешных за 1 ч", 'sum(rate(agent_runs_total{status="succeeded"}[1h])) / clamp_min(sum(rate(agent_runs_total[1h])), 1e-9)',
           unit="percentunit", thresholds=[("red", None), ("orange", 0.8), ("green", 0.95)])
    b.stat("Уточнений (needs_input)", 'sum(rate(agent_runs_total{status="needs_input"}[1h])) / clamp_min(sum(rate(agent_runs_total[1h])), 1e-9)', unit="percentunit")
    b.stat("Доля 👍 (24 ч)", 'sum(increase(run_feedback_total{score="1"}[24h])) / clamp_min(sum(increase(run_feedback_total[24h])), 1e-9)',
           unit="percentunit", thresholds=[("red", None), ("orange", 0.6), ("green", 0.8)])
    b.stat("p95 длительности Run", 'histogram_quantile(0.95, sum by (le) (rate(agent_run_duration_seconds_bucket[1h])))', unit="s")
    b.stat("Ответы-fallback (1 ч)", 'sum(increase(agent_fallback_answers_total[1h]))', decimals=0,
           thresholds=[("green", None), ("orange", 1), ("red", 5)])
    b.ts("Запуски по статусам", [('sum by (status) (rate(agent_runs_total[5m])) * 60', "{{status}}")], unit="short", stack=True,
         description="Run в минуту по терминальному статусу")
    b.ts("Длительность Run и ожидание в очереди", [
        ('histogram_quantile(0.5, sum by (le) (rate(agent_run_duration_seconds_bucket[5m])))', "run p50"),
        ('histogram_quantile(0.95, sum by (le) (rate(agent_run_duration_seconds_bucket[5m])))', "run p95"),
        ('histogram_quantile(0.95, sum by (le) (rate(agent_run_queue_wait_seconds_bucket[5m])))', "queue wait p95"),
    ], unit="s")
    b.ts("Намерения (planner)", [('sum by (intent) (rate(agent_intents_total[15m])) * 60', "{{intent}}")], stack=True)
    b.ts("Обратная связь пользователей", [('sum by (score) (increase(run_feedback_total[1h]))', "score {{score}}")])
    b.row("Агенты и траектории")
    b.ts("Латентность узлов p95", [('histogram_quantile(0.95, sum by (le, node) (rate(agent_node_duration_seconds_bucket[10m])))', "{{node}}")], unit="s")
    b.ts("Ошибки узлов", [('sum by (node) (rate(agent_node_runs_total{status="failed"}[10m])) * 60', "{{node}}")])
    b.ts("Вердикты валидатора", [('sum by (verdict, source) (rate(validator_verdicts_total[15m])) * 60', "{{verdict}} / {{source}}")], stack=True)
    b.ts("Нарушения grounding (галлюцинации)", [('sum by (kind) (increase(grounding_violations_total[15m]))', "{{kind}}")])
    b.ts("Длина траектории (шагов на Run)", [
        ('histogram_quantile(0.5, sum by (le) (rate(agent_run_steps_bucket[30m])))', "p50"),
        ('histogram_quantile(0.95, sum by (le) (rate(agent_run_steps_bucket[30m])))', "p95"),
        ('sum(rate(agent_revisions_sum[30m])) / clamp_min(sum(rate(agent_revisions_count[30m])), 1e-9)', "исправлений writer (среднее)"),
    ], w=8)
    b.ts("Вызовы инструментов", [('sum by (tool, status) (rate(tool_calls_total[10m])) * 60', "{{tool}} {{status}}")], w=8)
    b.ts("Латентность инструментов p95", [('histogram_quantile(0.95, sum by (le, tool) (rate(tool_duration_seconds_bucket[10m])))', "{{tool}}")], unit="s", w=8)
    b.row("Память и кэш")
    b.ts("Запись фактов (L2)", [('sum by (operation) (increase(memory_facts_written_total[1h]))', "{{operation}}")], w=8)
    b.ts("Чтение памяти", [('sum by (kind) (rate(memory_retrievals_total[10m])) * 60', "{{kind}}")], w=8)
    b.ts("Кэш инструментов (hit/miss)", [('sum by (result) (rate(tool_cache_total[10m])) * 60', "{{result}}")], w=8)
    b.row("Офлайн-evals")
    b.table("Последний прогон evals", 'eval_score', w=12)
    b.ts("Ключевые метрики evals", [('eval_score{metric=~"pass_rate|grounded_rate|intent_accuracy|filter_accuracy"}', "{{metric}}")], unit="percentunit", w=12)
    b.row("Логи и трейсы")
    b.logs("Логи сервисов (Loki, OTLP)", '{service_name=~"dogma-agents.*"}')
    b.traces("Последние Run (Tempo, TraceQL)", '{ name = "agent.run" }')
    return b


def llm() -> Board:
    b = Board("dogma-llm", "DOGMA Agents — LLM", "Токены, стоимость, латентность и ошибки по моделям и ролям роутера")
    b.row("Сводка")
    b.stat("Токенов за 24 ч", 'sum(increase(llm_tokens_total[24h]))', decimals=0)
    b.stat("Токенов на Run", 'sum(increase(llm_tokens_total[1h])) / clamp_min(sum(increase(agent_runs_total[1h])), 1e-9)', decimals=0)
    b.stat("Стоимость за 24 ч", 'sum(increase(llm_cost_usd_total[24h]))', unit="currencyUSD", decimals=4)
    b.stat("Доля ошибок LLM", 'sum(rate(llm_requests_total{status="error"}[1h])) / clamp_min(sum(rate(llm_requests_total[1h])), 1e-9)',
           unit="percentunit", thresholds=[("green", None), ("orange", 0.02), ("red", 0.1)])
    b.stat("Эскалаций fast→main (24 ч)", 'sum(increase(llm_escalations_total[24h]))', decimals=0)
    b.stat("Невалидный вывод (24 ч)", 'sum(increase(llm_invalid_output_total[24h]))', decimals=0)
    b.row("По моделям")
    b.ts("Токены/с по моделям", [('sum by (model, kind) (rate(llm_tokens_total[5m]))', "{{model}} {{kind}}")], stack=True)
    b.ts("Токены по ролям роутера", [('sum by (role) (increase(llm_tokens_total[1h]))', "{{role}}")], stack=True)
    b.ts("Латентность p50/p95 по моделям", [
        ('histogram_quantile(0.5, sum by (le, model) (rate(llm_request_duration_seconds_bucket[10m])))', "{{model}} p50"),
        ('histogram_quantile(0.95, sum by (le, model) (rate(llm_request_duration_seconds_bucket[10m])))', "{{model}} p95"),
    ], unit="s")
    b.ts("Запросы по статусу", [('sum by (model, status) (rate(llm_requests_total[5m])) * 60', "{{model}} {{status}}")])
    b.ts("Стоимость по ролям", [('sum by (role, model) (increase(llm_cost_usd_total[1h]))', "{{role}} {{model}}")], unit="currencyUSD")
    b.ts("Невалидный вывод и эскалации", [
        ('sum by (role, kind) (increase(llm_invalid_output_total[1h]))', "invalid {{role}} {{kind}}"),
        ('sum by (from_role, to_role) (increase(llm_escalations_total[1h]))', "escalate {{from_role}}→{{to_role}}"),
    ])
    b.row("Трейсы LLM")
    b.traces("Медленные вызовы моделей (> 10 с)", '{ name =~ "llm.chat.*" && duration > 10s }')
    return b


def infra() -> Board:
    b = Board("dogma-infra", "DOGMA Agents — инфраструктура", "CPU/RAM/сеть контейнеров (cAdvisor), очередь, синхронизация, песочница")
    b.row("Доступность")
    b.table("Сервисы (up)", 'up', w=8, h=8)
    b.ts("Очередь Run", [('max(runs_queue_depth)', "в очереди"), ('sum(runs_in_progress)', "выполняется")], w=8)
    b.ts("Аренды", [('sum(increase(worker_leases_lost_total[1h]))', "потеряно"), ('sum(increase(worker_runs_requeued_total[1h]))', "возвращено в очередь")], w=8)
    b.row("Ресурсы контейнеров")
    b.ts("CPU по контейнерам", [('sum by (name) (rate(container_cpu_usage_seconds_total{name!=""}[1m]))', "{{name}}")], unit="percentunit")
    b.ts("Память по контейнерам", [('sum by (name) (container_memory_working_set_bytes{name!=""})', "{{name}}")], unit="bytes")
    b.ts("Сеть (приём)", [('sum by (name) (rate(container_network_receive_bytes_total{name!=""}[1m]))', "{{name}}")], unit="Bps")
    b.ts("GPU (профиль gpu, DCGM)", [('avg by (gpu) (DCGM_FI_DEV_GPU_UTIL)', "GPU {{gpu}} util %"),
                                     ('avg by (gpu) (DCGM_FI_DEV_FB_USED)', "GPU {{gpu}} VRAM MiB")],
         description="Заполняется только при запуске с docker-compose.gpu.yml (NVIDIA + dcgm-exporter)")
    b.row("Каталог и песочница")
    b.stat("Квартир в каталоге", 'max(catalog_available_apartments)', decimals=0, w=6)
    b.stat("С последней синхронизации", 'time() - max(catalog_sync_last_success_timestamp_seconds > 0)', unit="s", w=6)
    b.ts("Синхронизации", [('sum by (status) (increase(catalog_sync_runs_total[6h]))', "{{status}}")], w=6, h=4)
    b.ts("Песочница", [('sum by (status) (increase(sandbox_executions_total[1h]))', "{{status}}")], w=6, h=4)
    b.row("Сервисный граф (Tempo metrics-generator)")
    b.ts("Запросы между сервисами", [('sum by (client, server) (rate(traces_service_graph_request_total[5m]))', "{{client}} → {{server}}")])
    b.ts("Span-метрики: самые медленные операции p95", [
        ('topk(8, histogram_quantile(0.95, sum by (le, span_name) (rate(traces_spanmetrics_latency_bucket[10m]))))', "{{span_name}}")
    ], unit="s")
    return b


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    for board in (overview(), llm(), infra()):
        path = OUT / f"{board.uid}.json"
        path.write_text(json.dumps(board.dump(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"{path}: {len(board.panels)} panels")
