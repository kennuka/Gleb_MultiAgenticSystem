"""Render the seven C4 diagrams to PNG/SVG with Graphviz (C4 colour conventions).

    python docs/diagrams/build_c4.py        # needs the `dot` binary (apt install graphviz)

Mermaid sources of the same diagrams live in docs/C4.md (they render on GitHub);
Graphviz gives a cleaner automatic layout for the report.
"""

from __future__ import annotations

import subprocess
import textwrap
from dataclasses import dataclass, field
from pathlib import Path

OUT = Path(__file__).parent
FONT = "DejaVu Sans"
COLORS = {
    "person": ("#08427b", "#ffffff"),
    "system": ("#1168bd", "#ffffff"),
    "external": ("#8a8a8a", "#ffffff"),
    "container": ("#438dd5", "#ffffff"),
    "db": ("#438dd5", "#ffffff"),
    "component": ("#85bbf0", "#000000"),
    "ext_container": ("#b3b3b3", "#000000"),
}


def wrap(text: str, width: int = 28) -> str:
    return "<BR/>".join(textwrap.wrap(text, width)) if text else ""


@dataclass
class Element:
    key: str
    name: str
    kind: str
    tech: str = ""
    description: str = ""

    def dot(self) -> str:
        fill, font = COLORS[self.kind]
        kind_label = {
            "person": "Person",
            "system": "Software System",
            "external": "External System",
            "container": "Container",
            "db": "Container: Database",
            "component": "Component",
            "ext_container": "Container",
        }[self.kind]
        meta = f"[{kind_label}{': ' + self.tech if self.tech else ''}]"
        label = (
            f'<<FONT POINT-SIZE="13"><B>{self.name}</B></FONT><BR/>'
            f'<FONT POINT-SIZE="9">{meta}</FONT>'
            + (f'<BR/><BR/><FONT POINT-SIZE="10">{wrap(self.description)}</FONT>' if self.description else "")
            + ">"
        )
        shape = {"person": "box", "db": "cylinder"}.get(self.kind, "box")
        style = "filled,rounded" if shape == "box" else "filled"
        return (
            f'"{self.key}" [label={label}, shape={shape}, style="{style}", fillcolor="{fill}", '
            f'fontcolor="{font}", color="{fill}", margin="0.2,0.12", width=2.6];'
        )


@dataclass
class Diagram:
    name: str
    title: str
    rankdir: str = "TB"
    elements: list[Element] = field(default_factory=list)
    boundaries: dict[str, tuple[str, list[str]]] = field(default_factory=dict)
    relations: list[tuple[str, str, str]] = field(default_factory=list)

    def el(self, key: str, name: str, kind: str, tech: str = "", description: str = "") -> None:
        self.elements.append(Element(key, name, kind, tech, description))

    def boundary(self, key: str, label: str, members: list[str]) -> None:
        self.boundaries[key] = (label, members)

    def rel(self, source: str, target: str, label: str = "") -> None:
        self.relations.append((source, target, label))

    def render(self) -> None:
        by_key = {e.key: e for e in self.elements}
        inside = {m for _, members in self.boundaries.values() for m in members}
        lines = [
            "digraph G {",
            f'  graph [rankdir={self.rankdir}, fontname="{FONT}", labelloc=t, fontsize=18, '
            f'label=<<B>{self.title}</B>>, nodesep=0.5, ranksep=0.7, pad=0.4, bgcolor="white"];',
            f'  node [fontname="{FONT}"];',
            f'  edge [fontname="{FONT}", fontsize=9, color="#707070", fontcolor="#404040", arrowsize=0.7];',
        ]
        for key, (label, members) in self.boundaries.items():
            lines.append(
                f'  subgraph "cluster_{key}" {{ label=<<B>{label}</B>>; style="dashed,rounded"; '
                f'color="#444444"; fontsize=12; margin=16;'
            )
            lines.extend(f"    {by_key[m].dot()}" for m in members)
            lines.append("  }")
        lines.extend(f"  {e.dot()}" for e in self.elements if e.key not in inside)
        for source, target, label in self.relations:
            lines.append(f'  "{source}" -> "{target}" [label="{label}"];')
        lines.append("}")
        source = "\n".join(lines)
        (OUT / f"{self.name}.dot").write_text(source, encoding="utf-8")
        for fmt in ("png", "svg"):
            subprocess.run(
                ["dot", f"-T{fmt}", "-Gdpi=110" if fmt == "png" else "-Gdpi=72", "-o", str(OUT / f"{self.name}.{fmt}")],
                input=source.encode(),
                check=True,
            )
        print(f"{self.name}: {len(self.elements)} elements, {len(self.relations)} relations")


def landscape() -> Diagram:
    d = Diagram("c4-1-system-landscape", "C4 · System Landscape — DOGMA Agents", "LR")
    d.el("buyer", "Покупатель", "person", description="Ищет квартиру, считает ипотеку")
    d.el("operator", "Оператор / разработчик", "person", description="Следит за качеством и инфраструктурой")
    d.el("agents", "DOGMA Agents", "system", description="Мультиагентный консультант по новостройкам")
    d.el("obs", "Observability", "system", description="Метрики, логи, трейсы, траектории, алерты")
    d.el("llm", "LLM Runtime", "system", "Ollama", "Qwen3.5, Gemma 4, bge-m3")
    d.boundary("org", "Учебный проект", ["agents", "obs", "llm"])
    d.el("dogma", "dogma.ru", "external", description="Публичный JSON API каталога")
    d.el("registry", "registry.ollama.ai", "external", description="Веса открытых моделей")
    d.el("cloud", "OpenAI-совместимый API", "external", description="Облачная модель для роли (опц.)")
    d.el("tg", "Telegram", "external", description="Канал алертов (опц.)")
    d.rel("buyer", "agents", "запросы, HTTPS")
    d.rel("operator", "obs", "дашборды")
    d.rel("agents", "llm", "инференс")
    d.rel("agents", "dogma", "синхронизация каталога")
    d.rel("agents", "obs", "OTLP, /metrics")
    d.rel("llm", "registry", "скачивание моделей")
    d.rel("agents", "cloud", "роль по выбору")
    d.rel("obs", "tg", "алерты")
    return d


def context() -> Diagram:
    d = Diagram("c4-2-system-context", "C4 · System Context — DOGMA Agents", "LR")
    d.el("buyer", "Покупатель", "person", description="Пишет запрос своими словами")
    d.el("operator", "Оператор", "person")
    d.el("agents", "DOGMA Agents", "system",
         description="Регистрация, чат, граф агентов с валидатором, память, ответы только из фактов")
    d.el("dogma", "dogma.ru JSON API", "external", description="Квартиры, ЖК, цены")
    d.el("ollama", "Ollama", "external", description="Локальные LLM и эмбеддинги")
    d.el("obs", "Grafana-стек + Phoenix", "external", description="Наблюдаемость")
    d.rel("buyer", "agents", "запрос → квартиры и расчёты")
    d.rel("operator", "obs", "дашборды, трейсы, алерты")
    d.rel("agents", "dogma", "каталог (только sync)")
    d.rel("agents", "ollama", "chat / embed")
    d.rel("agents", "obs", "телеметрия")
    return d


def containers() -> Diagram:
    d = Diagram("c4-3-container", "C4 · Container — DOGMA Agents")
    d.el("buyer", "Покупатель", "person")
    d.el("spa", "Web UI", "container", "React, nginx", "Регистрация, чат, траектория Run, память, алерты")
    d.el("api", "API", "container", "FastAPI", "JWT, сессии, постановка Run, SSE, память, вебхук алертов")
    d.el("worker", "Worker", "container", "Python, LangGraph", "Граф агентов, журнал NodeRun, аренды, чекпойнты")
    d.el("sync", "Sync daemon", "container", "Python, httpx", "Парсер dogma.ru, UPSERT каталога")
    d.el("sandbox", "Code sandbox", "container", "Python, rlimits, gVisor", "Исполняет код аналитика без сети")
    d.el("ollama", "Ollama", "container", "llama.cpp", "qwen3.5:2b / 9b, gemma4, bge-m3")
    d.el("pg", "PostgreSQL + pgvector", "db", "16", "Каталог, Run/NodeRun, память L2, чекпойнты")
    d.el("redis", "Redis", "db", "7.4", "Память L1, кэш, pub/sub")
    d.boundary("app", "DOGMA Agents", ["spa", "api", "worker", "sync", "sandbox", "ollama", "pg", "redis"])
    d.el("otel", "OTel Collector", "container", "otelcol-contrib")
    d.el("tempo", "Tempo", "db", "traces")
    d.el("loki", "Loki", "db", "logs")
    d.el("phoenix", "Phoenix", "db", "LLM traces")
    d.el("prom", "Prometheus", "db", "metrics")
    d.el("am", "Alertmanager", "container")
    d.el("grafana", "Grafana", "container", "dashboards")
    d.boundary("o11y", "Observability", ["otel", "tempo", "loki", "phoenix", "prom", "am", "grafana"])
    d.el("dogma", "dogma.ru", "external")
    d.rel("buyer", "spa", "HTTPS")
    d.rel("spa", "api", "REST, SSE")
    d.rel("api", "pg", "SQL, INSERT run")
    d.rel("api", "redis", "SUBSCRIBE")
    d.rel("worker", "pg", "SKIP LOCKED, журнал")
    d.rel("worker", "redis", "L1, кэш, PUBLISH")
    d.rel("worker", "ollama", "chat / embed")
    d.rel("worker", "sandbox", "POST /execute")
    d.rel("sync", "dogma", "HTTPS")
    d.rel("sync", "pg", "UPSERT")
    d.rel("worker", "otel", "OTLP")
    d.rel("api", "otel", "OTLP")
    d.rel("otel", "tempo", "traces")
    d.rel("otel", "phoenix", "traces")
    d.rel("otel", "loki", "logs")
    d.rel("prom", "worker", "scrape")
    d.rel("prom", "am", "alerts")
    d.rel("am", "api", "webhook")
    d.rel("grafana", "prom", "PromQL")
    return d


def components() -> Diagram:
    d = Diagram("c4-4-component-worker", "C4 · Component — Worker (агентная система)")
    d.el("loop", "Worker loop", "component", "asyncio", "LISTEN/NOTIFY, claim, heartbeat, reaper")
    d.el("engine", "RunExecutor", "component", "engine.py", "Обёртка узлов: NodeRun, ретраи, отмена, спаны")
    d.el("fsm", "FSM", "component", "fsm.py", "Переходы Run/NodeRun compare-and-set")
    d.el("graph", "StateGraph", "component", "LangGraph", "Условные рёбра, чекпойнты")
    d.el("planner", "Planner", "component", "fast LLM", "Интент, сложность, скиллы")
    d.el("search", "Search agent", "component", "main/fast + hints.py", "Текст → фильтры → поиск")
    d.el("analyst", "Analyst", "component", "main, ReAct", "Ипотека, статистика, сравнение, код")
    d.el("writer", "Writer", "component", "main LLM", "Ответ только из фактов")
    d.el("validator", "Validator", "component", "grounding + Gemma", "approve / revise")
    d.el("memory", "Memory agent", "component", "fast + embed", "Факты, эпизоды, свёртка")
    d.el("router", "LLM Router", "component", "router.py", "Роль → модель, семафоры, токены, спаны")
    d.el("tools", "Tool registry", "component", "tools/*", "Поиск, статистика, ипотека, run_python, кэш")
    d.el("mem", "Memory layers", "component", "memory/*", "L1 Redis, L2 pgvector, L3 скиллы/SOUL")
    d.boundary("w", "Worker", ["loop", "engine", "fsm", "graph", "planner", "search", "analyst", "writer",
                               "validator", "memory", "router", "tools", "mem"])
    d.el("pg", "PostgreSQL", "db")
    d.el("redis", "Redis", "db")
    d.el("ollama", "Ollama", "ext_container")
    d.el("sandbox", "Sandbox", "ext_container")
    d.rel("loop", "engine", "execute(run)")
    d.rel("engine", "fsm", "transition")
    d.rel("engine", "graph", "ainvoke / resume")
    for node in ("planner", "search", "analyst", "writer", "validator", "memory"):
        d.rel("graph", node, "")
    d.rel("planner", "router", "structured")
    d.rel("writer", "router", "chat")
    d.rel("validator", "router", "validator role")
    d.rel("search", "tools", "search_apartments")
    d.rel("analyst", "tools", "tool calls")
    d.rel("memory", "mem", "upsert facts")
    d.rel("router", "ollama", "HTTP")
    d.rel("tools", "pg", "SQL")
    d.rel("tools", "sandbox", "run_python")
    d.rel("mem", "redis", "L1")
    d.rel("mem", "pg", "L2")
    d.rel("fsm", "pg", "UPDATE … WHERE")
    return d


def code() -> Diagram:
    d = Diagram("c4-5-code", "C4 · Code — оркестрация и агенты", "LR")
    d.el("executor", "RunExecutor", "component", "class", "execute(run), _wrap(node), _finish()")
    d.el("ctx", "RunContext", "component", "dataclass", "run_id, owner, next_seq, lease_lost, токены")
    d.el("state", "AgentState", "component", "TypedDict", "plan, search, facts, draft, verdict, answer")
    d.el("router", "LLMRouter", "component", "class", "chat(role), structured(role, schema), embed()")
    d.el("provider", "ChatProvider", "component", "Protocol", "chat(model, request) → ChatResult")
    d.el("ollama", "OllamaProvider", "component", "class", "/api/chat, think=false, format")
    d.el("openai", "OpenAICompatibleProvider", "component", "class", "chat.completions")
    d.el("registry", "ToolRegistry", "component", "class", "execute(name, args, ctx), cache")
    d.el("tool", "Tool", "component", "Protocol", "args_model, run(args, ctx) → ToolResult")
    d.el("fact", "Fact", "component", "pydantic", "key, number|text, unit, source")
    d.el("workspace", "Workspace", "component", "class", "SOUL/GUARDRAILS + skills → system prompt")
    d.rel("executor", "ctx", "has")
    d.rel("executor", "state", "graph state")
    d.rel("executor", "router", "capture_calls()")
    d.rel("router", "provider", "uses")
    d.rel("ollama", "provider", "implements")
    d.rel("openai", "provider", "implements")
    d.rel("registry", "tool", "holds")
    d.rel("tool", "fact", "produces")
    d.rel("state", "fact", "ledger")
    d.rel("executor", "workspace", "prompts (via nodes)")
    return d


def dynamic() -> Diagram:
    d = Diagram("c4-6-dynamic", "C4 · Dynamic — «студия в Самолёте до 7 млн + ипотека»", "LR")
    d.el("buyer", "Покупатель", "person")
    d.el("spa", "Web UI", "container")
    d.el("api", "API", "container")
    d.el("pg", "PostgreSQL", "db")
    d.el("worker", "Worker / LangGraph", "container")
    d.el("ollama", "Ollama", "container")
    d.el("sandbox", "Sandbox", "container")
    d.el("redis", "Redis", "db")
    d.rel("buyer", "spa", "1. сообщение")
    d.rel("spa", "api", "2. POST /runs")
    d.rel("api", "pg", "3. run(queued) → NOTIFY")
    d.rel("worker", "pg", "4. claim SKIP LOCKED; 7. SQL-поиск")
    d.rel("worker", "ollama", "5. planner; 6. search; 8. analyst; 10. writer, validator")
    d.rel("worker", "sandbox", "9. run_python (опц.)")
    d.rel("worker", "redis", "11. PUBLISH node.*")
    d.rel("api", "spa", "12. SSE: траектория + ответ")
    return d


def deployment() -> Diagram:
    d = Diagram("c4-7-deployment", "C4 · Deployment — docker compose (dev/demo) и целевой Kubernetes")
    d.el("spa", "frontend", "container", "nginx-unprivileged :8080")
    d.el("api", "api", "container", "uvicorn :8000")
    d.el("grafana", "grafana / phoenix / prometheus", "container", ":3000 :6006 :9090")
    d.boundary("edge", "сеть edge (bridge, порты наружу)", ["spa", "api", "grafana"])
    d.el("worker", "worker", "container", "read-only, cap_drop ALL, no-new-privileges")
    d.el("pg", "postgres", "db", "pgvector:pg16")
    d.el("redis", "redis", "db", "7.4")
    d.el("ollama", "ollama", "container", "CPU / GPU override")
    d.el("obs", "otel / tempo / loki / alertmanager", "container")
    d.boundary("core", "сеть core (internal: без интернета)", ["worker", "pg", "redis", "ollama", "obs"])
    d.el("sandbox", "sandbox", "container", "runc / runsc (gVisor)", "pids 64, 768 MB, read-only")
    d.boundary("sbx", "сеть sandbox (internal)", ["sandbox"])
    d.el("sync", "sync", "container", "egress → dogma.ru")
    d.boundary("egress", "сеть egress (интернет)", ["sync"])
    d.el("k8sw", "worker Deployment", "container", "K8s", "HPA по runs_queue_depth")
    d.el("k8ss", "Agent Sandbox", "container", "gVisor / Kata RuntimeClass", "NetworkPolicy deny-all")
    d.el("vllm", "vLLM", "container", "GPU nodes", "OpenAI-совместимый API")
    d.boundary("prod", "Целевой продакшен: Kubernetes", ["k8sw", "k8ss", "vllm"])
    d.rel("spa", "api", "/api")
    d.rel("api", "pg", "")
    d.rel("worker", "pg", "")
    d.rel("worker", "ollama", "")
    d.rel("worker", "sandbox", "")
    d.rel("sync", "pg", "")
    d.rel("k8sw", "k8ss", "")
    d.rel("k8sw", "vllm", "")
    return d


if __name__ == "__main__":
    for build in (landscape, context, containers, components, code, dynamic, deployment):
        build().render()
