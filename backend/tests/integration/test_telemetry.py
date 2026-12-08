"""Trajectory spans: run → agent nodes → LLM calls / tools, with GenAI/OpenInference attrs."""

from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.deps import AgentDeps
from app.orchestration.engine import RunExecutor
from tests.doubles import ScriptedProvider, text_reply
from tests.integration.test_engine import (
    APPROVE,
    FAST,
    GOOD_ANSWER,
    MAIN,
    MEMORY,
    SEARCH_CALL,
    STUDIO_QUERY,
    VALIDATOR,
    plan,
    run_once,
)

EXPORTER = InMemorySpanExporter()
_provider = TracerProvider()
_provider.add_span_processor(SimpleSpanProcessor(EXPORTER))
trace.set_tracer_provider(_provider)


async def test_run_produces_a_trajectory_trace(
    env: tuple[RunExecutor, ScriptedProvider, AgentDeps],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    EXPORTER.clear()
    executor, provider, _ = env
    provider.add(FAST, plan(), MEMORY)
    provider.add(MAIN, SEARCH_CALL, text_reply(GOOD_ANSWER))
    provider.add(VALIDATOR, APPROVE)

    run = await run_once(session_factory, executor, STUDIO_QUERY)
    spans = EXPORTER.get_finished_spans()
    by_name = {s.name: s for s in spans}

    root = by_name["agent.run"]
    assert run.trace_id == format(root.context.trace_id, "032x")
    assert {s.context.trace_id for s in spans} == {root.context.trace_id}
    for node in ("planner", "search_agent", "writer", "validator", "memory"):
        assert by_name[f"agent.{node}"].parent.span_id == root.context.span_id  # type: ignore[union-attr]
    llm = by_name[f"llm.chat {VALIDATOR}"]
    assert llm.attributes is not None
    assert llm.attributes["openinference.span.kind"] == "LLM"
    assert llm.attributes["llm.role"] == "validator"
    assert int(llm.attributes["llm.token_count.prompt"]) > 0  # type: ignore[arg-type]
    assert "Черновик ответа" in str(llm.attributes["input.value"])
    tool = by_name["tool.search_apartments"]
    assert tool.parent.span_id == by_name["agent.search_agent"].context.span_id  # type: ignore[union-attr]
    assert tool.attributes is not None and tool.attributes["tool.facts"] > 0  # type: ignore[operator]
