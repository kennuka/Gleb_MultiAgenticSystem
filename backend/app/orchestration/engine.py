"""Executes one claimed Run: graph invocation, NodeRun journal, finalisation.

Every graph node is wrapped so that it (1) checks cancellation and lease ownership,
(2) gets an immutable NodeRun row per attempt with input/output snapshots, model, tokens
and latency, (3) runs inside an OpenTelemetry span, (4) retries transient LLM failures,
(5) publishes progress events for the UI.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, cast

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode
from sqlalchemy import func, select

from app.agents.deps import AgentDeps
from app.agents.graph import NodeFn, build_graph
from app.agents.state import AgentState
from app.core import metrics
from app.db.models import LLMCall, NodeRun, NodeRunStatus, Run, RunStatus, utcnow
from app.db.users import ChatRepository
from app.exceptions import AppError, LLMRateLimitedError, LLMUnavailableError
from app.llm.router import CallLog, capture_calls
from app.memory.short_term import Turn
from app.orchestration.events import publish
from app.orchestration.fsm import LeaseLostError, transition_node, transition_run

logger = logging.getLogger(__name__)
tracer = trace.get_tracer("dogma.agents")

TRANSIENT_ERRORS = (LLMUnavailableError, LLMRateLimitedError, TimeoutError)
_SNAPSHOT_STRING = 1500
_SNAPSHOT_LIST = 12
_CHAIN_NODES = {"load_context", "fallback"}


class RunCancelledError(Exception):
    pass


@dataclass(slots=True)
class RunContext:
    run_id: uuid.UUID
    user_id: uuid.UUID
    session_id: uuid.UUID
    owner: str
    next_seq: int
    lease_lost: bool = False
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: Decimal = Decimal(0)
    node_attempts: dict[str, int] = field(default_factory=dict)
    steps: int = 0


current_run: ContextVar[RunContext | None] = ContextVar("current_run", default=None)


def snapshot(value: Any, depth: int = 0) -> Any:
    """Compact JSON-safe copy of state for the NodeRun journal."""
    if depth > 4:
        return "…"
    if isinstance(value, str):
        return value if len(value) <= _SNAPSHOT_STRING else value[:_SNAPSHOT_STRING] + "…"
    if isinstance(value, dict):
        if "facts" in value and isinstance(value["facts"], list):
            value = {
                **value,
                "facts": {
                    "count": len(value["facts"]),
                    "keys": [f.get("key") for f in value["facts"][:20]],
                },
            }
        return {str(k): snapshot(v, depth + 1) for k, v in value.items()}
    if isinstance(value, list | tuple):
        items = [snapshot(v, depth + 1) for v in list(value)[:_SNAPSHOT_LIST]]
        if len(value) > _SNAPSHOT_LIST:
            items.append(f"… ещё {len(value) - _SNAPSHOT_LIST}")
        return items
    if value is None or isinstance(value, bool | int | float):
        return value
    return str(value)


_INPUT_KEYS = {
    "load_context": ("message",),
    "planner": ("message", "history", "memory"),
    "search_agent": ("message", "plan", "profile"),
    "analyst": ("message", "plan", "search"),
    "writer": ("message", "plan", "revisions", "feedback"),
    "validator": ("message", "draft", "revisions"),
    "fallback": ("search",),
    "memory": ("message", "verdict", "answer_source"),
}


def node_input(name: str, state: AgentState) -> dict[str, Any]:
    keys = _INPUT_KEYS.get(name, ("message",))
    data = {key: state.get(key) for key in keys if state.get(key) is not None}
    data["facts"] = {"count": len(state.get("facts", []))}
    result: dict[str, Any] = snapshot(data)
    return result


class RunExecutor:
    def __init__(
        self,
        deps: AgentDeps,
        *,
        owner: str,
        checkpointer: BaseCheckpointSaver[Any] | None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._deps = deps
        self._owner = owner
        self._sleep = sleep
        self._graph = build_graph(deps, checkpointer=checkpointer, wrap=self._wrap)
        self._checkpointed = checkpointer is not None

    # ------------------------------------------------------------------- execution

    async def execute(self, run: Run) -> None:
        settings = self._deps.settings
        ctx = RunContext(
            run_id=run.id,
            user_id=run.user_id,
            session_id=run.session_id,
            owner=self._owner,
            next_seq=await self._next_seq(run.id),
        )
        token = current_run.set(ctx)
        started = time.perf_counter()
        if run.started_at is not None:
            metrics.RUN_QUEUE_WAIT.observe(
                max((run.started_at - run.created_at).total_seconds(), 0)
            )
        with tracer.start_as_current_span("agent.run") as span:
            span.set_attributes(
                {
                    "openinference.span.kind": "CHAIN",
                    "run.id": str(run.id),
                    "run.attempt": run.attempt,
                    "session.id": str(run.session_id),
                    "user.id": str(run.user_id),
                    "input.value": run.input[:2000],
                }
            )
            trace_id = format(span.get_span_context().trace_id, "032x")
            await self._save_trace_id(run.id, trace_id)
            await publish(
                self._deps.redis,
                run.id,
                {"type": "run.started", "attempt": run.attempt, "trace_id": trace_id},
            )
            try:
                async with asyncio.timeout(settings.run_timeout_seconds):
                    final_state = await self._invoke(run)
                status = (
                    RunStatus.NEEDS_INPUT if final_state.get("needs_input") else RunStatus.SUCCEEDED
                )
                await self._finish_success(run, ctx, final_state, status)
                span.set_attribute("output.value", str(final_state.get("answer", ""))[:2000])
            except RunCancelledError:
                await self._finish(run, ctx, RunStatus.CANCELLED, "cancelled", "Запрос отменён.")
            except LeaseLostError:
                metrics.LEASES_LOST.inc()
                logger.warning("lease lost, abandoning run", extra={"run_id": str(run.id)})
                span.set_status(Status(StatusCode.ERROR, "lease_lost"))
                return
            except asyncio.CancelledError:
                if ctx.lease_lost:
                    metrics.LEASES_LOST.inc()
                    logger.warning("lease lost during execution", extra={"run_id": str(run.id)})
                    return
                raise
            except TimeoutError:
                span.set_status(Status(StatusCode.ERROR, "run_timeout"))
                await self._finish(
                    run,
                    ctx,
                    RunStatus.FAILED,
                    "run_timeout",
                    "Обработка заняла слишком много времени.",
                )
            except AppError as exc:
                span.set_status(Status(StatusCode.ERROR, exc.code))
                await self._finish(run, ctx, RunStatus.FAILED, exc.code, exc.message)
            except Exception as exc:
                logger.exception("run failed", extra={"run_id": str(run.id)})
                span.record_exception(exc)
                span.set_status(Status(StatusCode.ERROR, "internal_error"))
                await self._finish(
                    run, ctx, RunStatus.FAILED, "internal_error", "Внутренняя ошибка агента."
                )
            finally:
                current_run.reset(token)
                elapsed = time.perf_counter() - started
                span.set_attribute("run.duration_s", round(elapsed, 3))

    async def _invoke(self, run: Run) -> AgentState:
        config: RunnableConfig = {"configurable": {"thread_id": str(run.id)}}
        payload: AgentState | None = {
            "run_id": str(run.id),
            "user_id": str(run.user_id),
            "session_id": str(run.session_id),
            "message": run.input,
        }
        if self._checkpointed:
            snapshot_state = await self._graph.aget_state(config)
            if snapshot_state.next:
                logger.info(
                    "resuming run from checkpoint",
                    extra={"run_id": str(run.id), "next": list(snapshot_state.next)},
                )
                payload = None
            elif snapshot_state.values and snapshot_state.values.get("answer") is not None:
                return cast(AgentState, snapshot_state.values)
        result = await self._graph.ainvoke(payload, config)
        return cast(AgentState, result)

    # ------------------------------------------------------------------ node wrapper

    def _wrap(self, name: str, fn: NodeFn) -> NodeFn:
        async def wrapped(state: AgentState) -> dict[str, Any]:
            ctx = current_run.get()
            if ctx is None:  # graph used outside the executor (tests of the graph itself)
                return await fn(state)
            settings = self._deps.settings
            for attempt in range(1, settings.node_max_attempts + 1):
                await self._ensure_active(ctx)
                ctx.node_attempts[name] = ctx.node_attempts.get(name, 0) + 1
                node_run_id, seq = await self._start_node(ctx, name, ctx.node_attempts[name], state)
                started = time.perf_counter()
                with tracer.start_as_current_span(f"agent.{name}") as span, capture_calls() as log:
                    span.set_attributes(
                        {
                            "openinference.span.kind": "CHAIN" if name in _CHAIN_NODES else "AGENT",
                            "agent.name": name,
                            "agent.attempt": attempt,
                            "run.id": str(ctx.run_id),
                            "node_run.seq": seq,
                        }
                    )
                    span_id = format(span.get_span_context().span_id, "016x")
                    try:
                        update = await asyncio.wait_for(fn(state), settings.node_timeout_seconds)
                    except asyncio.CancelledError:
                        await asyncio.shield(
                            self._finish_node(
                                ctx,
                                node_run_id,
                                name,
                                seq,
                                NodeRunStatus.FAILED,
                                started,
                                log,
                                span_id,
                                error="interrupted",
                            )
                        )
                        raise
                    except TRANSIENT_ERRORS as exc:
                        error = getattr(exc, "code", None) or type(exc).__name__
                        span.set_status(Status(StatusCode.ERROR, error))
                        await self._finish_node(
                            ctx,
                            node_run_id,
                            name,
                            seq,
                            NodeRunStatus.FAILED,
                            started,
                            log,
                            span_id,
                            error=error,
                        )
                        if attempt < settings.node_max_attempts:
                            await self._sleep(min(2**attempt, 10))
                            continue
                        if isinstance(exc, TimeoutError):
                            raise LLMUnavailableError(
                                f"Шаг {name} не уложился в {settings.node_timeout_seconds} с"
                            ) from exc
                        raise
                    except Exception as exc:
                        span.record_exception(exc)
                        span.set_status(Status(StatusCode.ERROR, type(exc).__name__))
                        await self._finish_node(
                            ctx,
                            node_run_id,
                            name,
                            seq,
                            NodeRunStatus.FAILED,
                            started,
                            log,
                            span_id,
                            error=f"{type(exc).__name__}: {exc}"[:2000],
                        )
                        raise
                    await self._finish_node(
                        ctx,
                        node_run_id,
                        name,
                        seq,
                        NodeRunStatus.SUCCEEDED,
                        started,
                        log,
                        span_id,
                        output=update,
                    )
                    return update
            raise AssertionError("unreachable")  # pragma: no cover

        return wrapped

    async def _ensure_active(self, ctx: RunContext) -> None:
        if ctx.lease_lost:
            raise LeaseLostError(str(ctx.run_id))
        async with self._deps.session_factory() as session:
            row = (
                await session.execute(
                    select(Run.cancel_requested, Run.lease_owner, Run.status).where(
                        Run.id == ctx.run_id
                    )
                )
            ).one()
        if row.lease_owner != ctx.owner or row.status != RunStatus.RUNNING.value:
            raise LeaseLostError(str(ctx.run_id))
        if row.cancel_requested:
            raise RunCancelledError()

    async def _start_node(
        self, ctx: RunContext, name: str, attempt: int, state: AgentState
    ) -> tuple[uuid.UUID, int]:
        seq = ctx.next_seq
        ctx.next_seq += 1
        node_run = NodeRun(
            id=uuid.uuid4(),
            run_id=ctx.run_id,
            node=name,
            seq=seq,
            attempt=attempt,
            status=NodeRunStatus.RUNNING.value,
            input=node_input(name, state),
            started_at=utcnow(),
        )
        async with self._deps.session_factory() as session, session.begin():
            session.add(node_run)
        await publish(
            self._deps.redis,
            ctx.run_id,
            {
                "type": "node.started",
                "node": name,
                "seq": seq,
                "attempt": attempt,
                "node_run_id": str(node_run.id),
            },
        )
        return node_run.id, seq

    async def _finish_node(
        self,
        ctx: RunContext,
        node_run_id: uuid.UUID,
        name: str,
        seq: int,
        status: NodeRunStatus,
        started: float,
        log: CallLog,
        span_id: str,
        *,
        output: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> None:
        latency_ms = int((time.perf_counter() - started) * 1000)
        ctx.prompt_tokens += log.prompt_tokens
        ctx.completion_tokens += log.completion_tokens
        ctx.cost_usd += log.cost_usd
        ctx.steps += 1
        async with self._deps.session_factory() as session, session.begin():
            await transition_node(
                session,
                node_run_id,
                status,
                values={
                    "output": snapshot(output) if output is not None else None,
                    "error": error,
                    "model": ", ".join(log.models) or None,
                    "prompt_tokens": log.prompt_tokens,
                    "completion_tokens": log.completion_tokens,
                    "latency_ms": latency_ms,
                    "span_id": span_id,
                    "finished_at": utcnow(),
                },
            )
            session.add_all(
                LLMCall(
                    run_id=ctx.run_id,
                    node_run_id=node_run_id,
                    role=call.role,
                    provider=call.provider,
                    model=call.model,
                    prompt_tokens=call.prompt_tokens,
                    completion_tokens=call.completion_tokens,
                    latency_ms=call.latency_ms,
                    cost_usd=call.cost_usd,
                    ok=call.ok,
                    error=call.error,
                )
                for call in log.calls
            )
        metrics.NODE_RUNS.labels(node=name, status=status.value).inc()
        metrics.NODE_DURATION.labels(node=name, status=status.value).observe(latency_ms / 1000)
        await publish(
            self._deps.redis,
            ctx.run_id,
            {
                "type": "node.finished",
                "node": name,
                "seq": seq,
                "status": status.value,
                "latency_ms": latency_ms,
                "model": ", ".join(log.models) or None,
                "tokens": log.prompt_tokens + log.completion_tokens,
                "error": error,
            },
        )

    # ------------------------------------------------------------------ finalisation

    async def _finish_success(
        self, run: Run, ctx: RunContext, state: AgentState, status: RunStatus
    ) -> None:
        search = state.get("search") or {}
        verdict = state.get("verdict") or {}
        answer = state.get("answer") or ""
        result = {
            "answer": answer,
            "answer_source": state.get("answer_source"),
            "intent": (state.get("plan") or {}).get("intent"),
            "plan": state.get("plan"),
            "items": search.get("items", []),
            "filters": search.get("filters"),
            "total_found": search.get("total_found"),
            "candidates": search.get("candidates", []),
            "search_status": search.get("status"),
            "verdict": verdict,
            "revisions": state.get("revisions", 0),
            "facts_count": len(state.get("facts", [])),
            "facts": state.get("facts", []),
            "memory": state.get("memory_report", {}),
            "data_freshness": state.get("freshness"),
        }
        metrics.REVISIONS.observe(state.get("revisions", 0))
        payload = {
            "status": status.value,
            "items": result["items"],
            "candidates": result["candidates"],
            "answer_source": result["answer_source"],
            "verdict": verdict.get("verdict"),
        }
        await self._finish(
            run, ctx, status, None, None, result=result, answer=answer, payload=payload
        )

    async def _finish(
        self,
        run: Run,
        ctx: RunContext,
        status: RunStatus,
        error_code: str | None,
        error_message: str | None,
        *,
        result: dict[str, Any] | None = None,
        answer: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        text = (
            answer
            if answer is not None
            else (
                "Запрос отменён."
                if status is RunStatus.CANCELLED
                else f"Не удалось обработать запрос: {error_message}"
            )
        )
        async with self._deps.session_factory() as session, session.begin():
            await transition_run(
                session,
                run.id,
                RunStatus.RUNNING,
                status,
                owner=ctx.owner,
                values={
                    "result": result,
                    "error_code": error_code,
                    "error_message": error_message,
                    "finished_at": utcnow(),
                    "lease_owner": None,
                    "lease_expires_at": None,
                    "total_tokens": Run.total_tokens + ctx.prompt_tokens + ctx.completion_tokens,
                    "cost_usd": Run.cost_usd + ctx.cost_usd,
                },
            )
            await ChatRepository(session).add_message(
                run.session_id,
                "assistant",
                text,
                run_id=run.id,
                payload=payload or {"status": status.value, "error_code": error_code},
            )
        await self._deps.short_term.append(
            run.session_id, [Turn("user", run.input), Turn("assistant", text)]
        )
        duration = (utcnow() - run.started_at).total_seconds() if run.started_at else 0.0
        metrics.RUNS_TOTAL.labels(status=status.value).inc()
        metrics.RUN_DURATION.labels(status=status.value).observe(duration)
        metrics.RUN_STEPS.observe(ctx.steps)
        await publish(
            self._deps.redis,
            run.id,
            {"type": "run.finished", "status": status.value, "error_code": error_code},
        )
        logger.info(
            "run finished",
            extra={
                "run_id": str(run.id),
                "status": status.value,
                "error_code": error_code,
                "steps": ctx.steps,
                "prompt_tokens": ctx.prompt_tokens,
                "completion_tokens": ctx.completion_tokens,
            },
        )

    async def _next_seq(self, run_id: uuid.UUID) -> int:
        async with self._deps.session_factory() as session:
            value = await session.scalar(
                select(func.max(NodeRun.seq)).where(NodeRun.run_id == run_id)
            )
        return int(value or 0) + 1

    async def _save_trace_id(self, run_id: uuid.UUID, trace_id: str) -> None:
        if trace_id == "0" * 32:
            return
        async with self._deps.session_factory() as session, session.begin():
            run = await session.get(Run, run_id)
            if run is not None:
                run.trace_id = trace_id
