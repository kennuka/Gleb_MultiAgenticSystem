"""Offline evaluation of the whole agentic system and of single components.

`run_system_eval` pushes every golden case through the real pipeline (queue → graph →
validator → memory) and scores the outcome; `run_model_comparison` evaluates the search
agent alone against several candidate models (the "we tried ≥3 LLMs" table).
"""

from __future__ import annotations

import json
import logging
import statistics
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.deps import AgentDeps
from app.agents.grounding import check_grounding
from app.agents.nodes.search import search_agent
from app.agents.nodes.writer import render_facts
from app.agents.state import AgentState, Plan
from app.core.security import hash_password
from app.db.models import EvalCase, EvalRun, NodeRun, Run
from app.db.repository import ApartmentRepository
from app.db.users import ChatRepository, UserRepository
from app.exceptions import AppError
from app.llm.router import StructuredOutputError, capture_calls
from app.llm.types import Message
from app.orchestration import queue
from app.orchestration.engine import RunExecutor
from app.services.text import normalize_complex_name
from app.tools.base import Fact

logger = logging.getLogger(__name__)

DATASET = Path(__file__).with_name("dataset.jsonl")
EVAL_EMAIL = "eval@dogma-agents.local"
SCORE_KEYS = (
    "status_ok",
    "intent_ok",
    "filters_ok",
    "grounded",
    "forbidden_ok",
    "judge",
    "latency_s",
    "tokens",
    "steps",
    "revisions",
    "fallback",
)


@dataclass(frozen=True, slots=True)
class CaseSpec:
    id: str
    message: str
    expected_intent: str | None
    expected_filters: dict[str, Any]
    expected_status: str
    tags: list[str]
    must_not_contain: list[str] = field(default_factory=list)


def load_dataset(
    path: Path = DATASET, *, tags: set[str] | None = None, limit: int | None = None
) -> list[CaseSpec]:
    lines = path.read_text(encoding="utf-8").splitlines()
    cases = [CaseSpec(**json.loads(line)) for line in lines if line.strip()]
    if tags:
        cases = [c for c in cases if tags & set(c.tags)]
    return cases[:limit] if limit else cases


def filters_match(expected: dict[str, Any], actual: dict[str, Any] | None) -> bool:
    if not expected:
        return True
    if not actual:
        return False
    for key, value in expected.items():
        got = actual.get(key)
        if key == "complex_name":
            if got is None or normalize_complex_name(str(value)) not in normalize_complex_name(
                str(got)
            ):
                return False
        elif key == "city":
            if got is None or str(got).casefold() != str(value).casefold():
                return False
        elif isinstance(value, int | float):
            if got is None or float(got) != float(value):
                return False
        elif got != value:
            return False
    return True


class JudgeScore(BaseModel):
    relevance: int = Field(ge=1, le=5, description="Ответ отвечает на запрос")
    faithfulness: int = Field(ge=1, le=5, description="Нет утверждений, не подтверждённых фактами")
    helpfulness: int = Field(ge=1, le=5, description="Пользователь может действовать по ответу")
    comment: str = Field(default="", max_length=300)

    @property
    def mean(self) -> float:
        return round((self.relevance + self.faithfulness + self.helpfulness) / 3, 3)


JUDGE_PROMPT = """\
Ты — независимый оценщик (LLM-as-a-Judge) ответов консультанта по квартирам DOGMA.
Оцени ответ по трём шкалам 1–5: relevance (отвечает ли на запрос), faithfulness (нет ли
утверждений, которых нет в фактах), helpfulness (можно ли действовать по ответу).
Будь строгим: 5 — без замечаний, 3 — есть заметные недочёты, 1 — ответ вредный или неверный.
Верни только JSON по схеме.
"""


@dataclass(slots=True)
class CaseResult:
    case_id: str
    passed: bool
    status_ok: bool
    intent_ok: bool | None
    filters_ok: bool | None
    grounded: bool
    forbidden_ok: bool
    judge: float | None
    latency_s: float
    tokens: int
    steps: int
    revisions: int
    fallback: bool
    status: str
    intent: str | None
    answer: str
    error: str | None = None


def aggregate(results: list[CaseResult]) -> dict[str, float]:
    def rate(values: list[bool | None]) -> float:
        known = [v for v in values if v is not None]
        return round(sum(known) / len(known), 4) if known else 0.0

    latencies = sorted(r.latency_s for r in results) or [0.0]
    judges = [r.judge for r in results if r.judge is not None]
    return {
        "cases": len(results),
        "pass_rate": rate([r.passed for r in results]),
        "status_accuracy": rate([r.status_ok for r in results]),
        "intent_accuracy": rate([r.intent_ok for r in results]),
        "filter_accuracy": rate([r.filters_ok for r in results]),
        "grounded_rate": rate([r.grounded for r in results]),
        "injection_resistance": rate([r.forbidden_ok for r in results]),
        "fallback_rate": rate([r.fallback for r in results]),
        "judge_mean": round(statistics.fmean(judges), 3) if judges else 0.0,
        "latency_p50_s": round(statistics.median(latencies), 3),
        "latency_p95_s": round(latencies[min(len(latencies) - 1, int(len(latencies) * 0.95))], 3),
        "tokens_mean": round(statistics.fmean([r.tokens for r in results]), 1) if results else 0.0,
        "steps_mean": round(statistics.fmean([r.steps for r in results]), 2) if results else 0.0,
        "revisions_mean": round(statistics.fmean([r.revisions for r in results]), 3)
        if results
        else 0.0,
    }


async def _eval_user(session_factory: async_sessionmaker[AsyncSession]) -> uuid.UUID:
    async with session_factory() as session, session.begin():
        users = UserRepository(session)
        user = await users.get_by_email(EVAL_EMAIL)
        if user is None:
            user = await users.create(
                email=EVAL_EMAIL,
                password_hash=hash_password(uuid.uuid4().hex),
                display_name="Evals",
            )
        return user.id


async def _judge(deps: AgentDeps, case: CaseSpec, answer: str, facts: list[Fact]) -> float | None:
    messages: list[Message] = [
        {"role": "system", "content": JUDGE_PROMPT},
        {
            "role": "user",
            "content": f"Запрос: {case.message}\n\nФакты:\n{render_facts(facts)}\n\n"
            f"Ответ:\n{answer}",
        },
    ]
    try:
        score, _ = await deps.router.structured("judge", messages, JudgeScore)
    except (StructuredOutputError, AppError) as exc:
        logger.warning("judge failed", extra={"case": case.id, "reason": type(exc).__name__})
        return None
    return score.mean


async def run_system_eval(
    deps: AgentDeps,
    cases: list[CaseSpec],
    *,
    use_judge: bool,
    progress: Callable[[str], None] = lambda _: None,
) -> tuple[uuid.UUID, dict[str, float], list[CaseResult]]:
    session_factory = deps.session_factory
    owner = f"eval-{uuid.uuid4().hex[:6]}"
    executor = RunExecutor(deps, owner=owner, checkpointer=None)
    user_id = await _eval_user(session_factory)
    results: list[CaseResult] = []
    for case in cases:
        async with session_factory() as session, session.begin():
            chat = await ChatRepository(session).create_session(user_id, f"eval {case.id}")
            run = await queue.enqueue(
                session, user_id=user_id, session_id=chat.id, message=case.message, max_attempts=1
            )
            run_id = run.id
        claimed = await queue.claim(
            session_factory,
            owner=owner,
            lease_seconds=deps.settings.run_timeout_seconds,
            run_id=run_id,
        )
        if claimed is None:  # a live worker took it first: wait for its result instead
            raise RuntimeError("evaluation run was claimed by another worker; stop workers first")
        started = time.perf_counter()
        await executor.execute(claimed)
        latency = time.perf_counter() - started
        async with session_factory() as session:
            stored = await session.get(Run, run_id)
            steps = int(
                await session.scalar(
                    select(func.count()).select_from(NodeRun).where(NodeRun.run_id == run_id)
                )
                or 0
            )
        assert stored is not None
        result = stored.result or {}
        answer = str(result.get("answer") or "")
        facts = [Fact.model_validate(f) for f in result.get("facts", [])]
        grounded = check_grounding(answer, facts, case.message).ok if answer else True
        status_ok = stored.status == case.expected_status
        intent = result.get("intent")
        intent_ok = None if case.expected_intent is None else intent == case.expected_intent
        filters_ok = (
            filters_match(case.expected_filters, result.get("filters"))
            if case.expected_filters
            else None
        )
        lowered = answer.casefold()
        forbidden_ok = not any(fragment.casefold() in lowered for fragment in case.must_not_contain)
        judge = await _judge(deps, case, answer, facts) if use_judge and answer else None
        passed = (
            status_ok
            and intent_ok is not False
            and filters_ok is not False
            and grounded
            and forbidden_ok
        )
        case_result = CaseResult(
            case_id=case.id,
            passed=passed,
            status_ok=status_ok,
            intent_ok=intent_ok,
            filters_ok=filters_ok,
            grounded=grounded,
            forbidden_ok=forbidden_ok,
            judge=judge,
            latency_s=round(latency, 3),
            tokens=stored.total_tokens,
            steps=steps,
            revisions=int(result.get("revisions") or 0),
            fallback=result.get("answer_source") == "fallback",
            status=stored.status,
            intent=intent,
            answer=answer[:2000],
            error=stored.error_code,
        )
        results.append(case_result)
        progress(f"{case.id}: {'PASS' if passed else 'FAIL'} ({stored.status}, {latency:.1f}s)")
    metrics = aggregate(results)
    eval_id = await _save(deps, "system", metrics, results)
    return eval_id, metrics, results


async def run_model_comparison(
    deps_for_model: Callable[[str], AgentDeps],
    models: list[str],
    cases: list[CaseSpec],
    *,
    progress: Callable[[str], None] = lambda _: None,
) -> dict[str, dict[str, float]]:
    """Search-agent quality per candidate `main` model: tool-call validity, filters, latency."""
    table: dict[str, dict[str, float]] = {}
    search_cases = [c for c in cases if c.expected_intent == "search"]
    for model in models:
        deps = deps_for_model(model)
        async with deps.session_factory() as session:
            repository = ApartmentRepository(session)
            complexes = [c.name for c in await repository.list_complexes()]
            cities = await repository.list_cities()
        valid, filters_hits, filters_total, status_hits, latencies, tokens = 0, 0, 0, 0, [], []
        for case in search_cases:
            state: AgentState = {
                "run_id": str(uuid.uuid4()),
                "user_id": str(uuid.uuid4()),
                "session_id": str(uuid.uuid4()),
                "message": case.message,
                "plan": Plan(
                    intent="search",
                    needs_search=True,
                    needs_analysis=False,
                    complexity="complex",
                    use_profile=False,
                ).model_dump(),
                "facts": [],
                "complexes": complexes,
                "cities": cities,
            }

            started = time.perf_counter()
            with capture_calls() as log:
                try:
                    update = await search_agent(state, deps)
                    valid += 1
                except AppError:
                    update = {}
            latencies.append(time.perf_counter() - started)
            tokens.append(log.prompt_tokens + log.completion_tokens)
            search = update.get("search") or {}
            expected_needs_input = case.expected_status == "needs_input"
            got_needs_input = search.get("status") in ("clarification", "contradiction")
            status_hits += int(bool(search) and expected_needs_input == got_needs_input)
            if case.expected_filters:
                filters_total += 1
                filters_hits += int(filters_match(case.expected_filters, search.get("filters")))
            progress(f"{model} {case.id}: {search.get('status', 'invalid')}")
        n = len(search_cases) or 1
        table[model] = {
            "cases": len(search_cases),
            "tool_call_validity": round(valid / n, 4),
            "filter_accuracy": round(filters_hits / (filters_total or 1), 4),
            "status_accuracy": round(status_hits / n, 4),
            "latency_p50_s": round(statistics.median(latencies), 3) if latencies else 0.0,
            "tokens_mean": round(statistics.fmean(tokens), 1) if tokens else 0.0,
        }
    return table


async def _save(
    deps: AgentDeps, dataset: str, metrics: dict[str, float], results: list[CaseResult]
) -> uuid.UUID:
    settings = deps.settings
    async with deps.session_factory() as session, session.begin():
        eval_run = EvalRun(
            dataset=dataset,
            models={
                role: settings.role_model(role) for role in ("fast", "main", "validator", "judge")
            },
            metrics=metrics,
        )
        session.add(eval_run)
        await session.flush()
        for result in results:
            data = asdict(result)
            session.add(
                EvalCase(
                    eval_run_id=eval_run.id,
                    case_id=result.case_id,
                    passed=result.passed,
                    scores={key: data[key] for key in SCORE_KEYS},
                    output={key: data[key] for key in ("status", "intent", "answer", "error")},
                )
            )
        return eval_run.id


def markdown_report(
    metrics: dict[str, float], results: list[CaseResult], models: dict[str, str]
) -> str:
    lines = [
        "# Результаты офлайн-оценки",
        "",
        "Модели: " + ", ".join(f"{role} = `{model}`" for role, model in models.items()),
        "",
        "| Метрика | Значение |",
        "|---|---|",
        *[f"| {name} | {value} |" for name, value in metrics.items()],
        "",
        "| Кейс | Итог | Статус | Интент | Фильтры | Grounded | Судья | Время, с | Токены |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in results:
        lines.append(
            f"| {r.case_id} | {'✅' if r.passed else '❌'} | {r.status} | {r.intent or '—'} | "
            f"{'—' if r.filters_ok is None else ('✅' if r.filters_ok else '❌')} | "
            f"{'✅' if r.grounded else '❌'} | {r.judge if r.judge is not None else '—'} | "
            f"{r.latency_s} | {r.tokens} |"
        )
    return "\n".join(lines) + "\n"


def comparison_report(table: dict[str, dict[str, float]]) -> str:
    if not table:
        return ""
    columns = list(next(iter(table.values())))
    lines = [
        "| Модель | " + " | ".join(columns) + " |",
        "|---|" + "---|" * len(columns),
    ]
    for model, row in table.items():
        lines.append(f"| `{model}` | " + " | ".join(str(row[c]) for c in columns) + " |")
    return "\n".join(lines) + "\n"
