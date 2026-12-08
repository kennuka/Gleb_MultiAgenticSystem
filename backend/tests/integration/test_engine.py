"""End-to-end graph execution on real Postgres/Redis/checkpointer with a scripted LLM."""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any

import pytest
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from redis.asyncio import Redis
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.deps import AgentDeps
from app.config import Settings
from app.db.models import LLMCall, MemoryEpisode, MemoryFact, Message, NodeRun, Run, utcnow
from app.exceptions import LLMUnavailableError
from app.llm.types import ChatRequest, ChatResult
from app.orchestration import queue
from app.orchestration.engine import RunExecutor
from app.tools import default_registry
from tests.doubles import ScriptedProvider, json_reply, make_router, text_reply, tool_reply
from tests.integration.helpers import claim, make_user_and_chat, seed_catalog, submit

FAST, MAIN, VALIDATOR = "qwen3.5:2b", "qwen3.5:9b", "gemma4:e4b"
STUDIO_QUERY = "Найди студию в ЖК Самолёт до 7 млн, от 30 квадратов"
GOOD_ANSWER = (
    "Нашлось 3 студии в МКР Самолёт до 7 000 000 ₽:\n"
    "- [#3] 31,5 м², 2 этаж — 6 450 000 ₽\n"
    "- [#2] 30 м², 7 этаж — 6 450 000 ₽\n"
    "- [#4] 33 м² — 7 000 000 ₽"
)


def plan(intent: str = "search", **overrides: Any) -> ChatResult:
    payload = {
        "intent": intent,
        "needs_search": intent in ("search", "mortgage"),
        "needs_analysis": intent in ("mortgage", "market", "compare"),
        "complexity": "complex",
        "use_profile": False,
        "skills": [],
        "reasoning": "тест",
    }
    payload.update(overrides)
    return json_reply(payload)


APPROVE = json_reply({"verdict": "approve", "issues": [], "score": 5})
MEMORY = json_reply(
    {
        "facts": [
            {
                "key": "budget_max",
                "value": "7000000",
                "statement": "Бюджет пользователя — до 7 000 000 ₽",
                "confidence": 0.9,
            }
        ],
        "episode_summary": "искал студию в МКР Самолёт до 7 млн",
    }
)
SEARCH_CALL = tool_reply(
    "search_apartments",
    {"complex_name": "Самолёт", "rooms": 0, "max_price": 7_000_000, "min_area": 30},
)


@pytest.fixture
async def checkpointer(settings: Settings) -> AsyncIterator[AsyncPostgresSaver]:
    async with AsyncPostgresSaver.from_conn_string(settings.sync_database_url) as saver:
        await saver.setup()
        yield saver


@pytest.fixture
async def env(
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    redis: Redis,
    checkpointer: AsyncPostgresSaver,
) -> AsyncIterator[tuple[RunExecutor, ScriptedProvider, AgentDeps]]:
    await seed_catalog(session_factory)
    router, provider = make_router(settings)
    deps = AgentDeps.build(settings, router, default_registry(), session_factory, redis)

    async def no_sleep(_: float) -> None:
        return None

    executor = RunExecutor(deps, owner="w1", checkpointer=checkpointer, sleep=no_sleep)
    yield executor, provider, deps


async def run_once(
    session_factory: async_sessionmaker[AsyncSession], executor: RunExecutor, message: str
) -> Run:
    user_id, chat_id = await make_user_and_chat(session_factory)
    run_id = await submit(session_factory, user_id, chat_id, message)
    await executor.execute(await claim(session_factory))
    async with session_factory() as session:
        run = await session.get(Run, run_id)
        assert run is not None
        return run


async def nodes_of(
    session_factory: async_sessionmaker[AsyncSession], run_id: uuid.UUID
) -> list[NodeRun]:
    async with session_factory() as session:
        return list(
            (
                await session.scalars(
                    select(NodeRun).where(NodeRun.run_id == run_id).order_by(NodeRun.seq)
                )
            ).all()
        )


async def test_search_run_end_to_end(
    env: tuple[RunExecutor, ScriptedProvider, AgentDeps],
    session_factory: async_sessionmaker[AsyncSession],
    redis: Redis,
) -> None:
    executor, provider, _ = env
    provider.add(FAST, plan(), MEMORY)
    provider.add(MAIN, SEARCH_CALL, text_reply(GOOD_ANSWER))
    provider.add(VALIDATOR, APPROVE)

    run = await run_once(session_factory, executor, STUDIO_QUERY)

    assert run.status == "succeeded", (run.error_code, run.error_message)
    assert run.result is not None
    assert run.result["answer"] == GOOD_ANSWER
    assert run.result["answer_source"] == "writer"
    assert [item["id"] for item in run.result["items"]] == [3, 2, 4]
    assert run.result["verdict"]["verdict"] == "approve"
    assert run.result["verdict"]["grounding"]["unsupported_numbers"] == []
    assert run.total_tokens > 0
    assert run.lease_owner is None

    nodes = await nodes_of(session_factory, run.id)
    assert [n.node for n in nodes] == [
        "load_context",
        "planner",
        "search_agent",
        "writer",
        "validator",
        "memory",
    ]
    assert all(n.status == "succeeded" for n in nodes)
    assert nodes[2].model == MAIN and nodes[4].model == VALIDATOR
    assert nodes[2].output is not None and nodes[2].output["search"]["total_found"] == 3
    # Validator saw the writer's draft and the facts; it ran on the other model family.
    validator_request = next(r for m, r in provider.calls if m == VALIDATOR)
    assert "Реестр фактов" in validator_request.messages[1]["content"]

    async with session_factory() as session:
        calls = (await session.scalars(select(LLMCall).where(LLMCall.run_id == run.id))).all()
        assert {c.role for c in calls} == {"fast", "main", "validator", "embedding"} - {"embedding"}
        assistant = await session.scalar(
            select(Message).where(Message.run_id == run.id, Message.role == "assistant")
        )
        assert assistant is not None and assistant.content == GOOD_ANSWER
        assert assistant.payload is not None and assistant.payload["status"] == "succeeded"
        fact = await session.scalar(select(MemoryFact).where(MemoryFact.user_id == run.user_id))
        assert fact is not None and fact.value == "7000000" and fact.source_run_id == run.id
        assert await session.scalar(
            select(MemoryEpisode.summary).where(MemoryEpisode.run_id == run.id)
        )


async def test_hallucination_is_revised_by_grounding(
    env: tuple[RunExecutor, ScriptedProvider, AgentDeps],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    executor, provider, _ = env

    def fixed(model: str, request: ChatRequest) -> ChatResult:
        prompt = request.messages[-1]["content"]
        assert "5 900 000" in prompt and "[#99]" in prompt  # feedback reached the writer
        return text_reply(GOOD_ANSWER)

    provider.add(FAST, plan(), MEMORY)
    provider.add(MAIN, SEARCH_CALL, text_reply("Лучший вариант [#99] за 5 900 000 ₽."), fixed)
    provider.add(VALIDATOR, APPROVE)

    run = await run_once(session_factory, executor, STUDIO_QUERY)
    assert run.status == "succeeded"
    assert run.result is not None and run.result["revisions"] == 1
    nodes = [n.node for n in await nodes_of(session_factory, run.id)]
    assert nodes.count("writer") == 2 and nodes.count("validator") == 2
    # The first verdict came from code: the LLM validator was called only once.
    assert provider.models_called().count(VALIDATOR) == 1


async def test_persistent_hallucination_falls_back_to_template(
    env: tuple[RunExecutor, ScriptedProvider, AgentDeps],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    executor, provider, _ = env
    bad = text_reply("Есть квартира за 1 234 567 ₽.")
    provider.add(FAST, plan(), MEMORY)
    provider.add(MAIN, SEARCH_CALL, bad, bad, bad)

    run = await run_once(session_factory, executor, STUDIO_QUERY)
    assert run.status == "succeeded"
    assert run.result is not None
    assert run.result["answer_source"] == "fallback"
    assert "[#3]" in run.result["answer"] and "6 450 000 ₽" in run.result["answer"]
    nodes = [n.node for n in await nodes_of(session_factory, run.id)]
    assert nodes[-2:] == ["fallback", "memory"]
    assert VALIDATOR not in provider.models_called()


async def test_ambiguous_complex_needs_input(
    env: tuple[RunExecutor, ScriptedProvider, AgentDeps],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    executor, provider, _ = env
    provider.add(FAST, plan(), json_reply({"facts": [], "episode_summary": "уточнение ЖК"}))
    provider.add(MAIN, tool_reply("search_apartments", {"complex_name": "Парк"}))

    run = await run_once(session_factory, executor, "Квартиры в Парке")
    assert run.status == "needs_input"
    assert run.result is not None
    assert "Парк Победы" in run.result["answer"]
    assert run.result["candidates"]
    assert "writer" not in [n.node for n in await nodes_of(session_factory, run.id)]


async def test_inverted_range_is_a_contradiction_without_search_llm(
    env: tuple[RunExecutor, ScriptedProvider, AgentDeps],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    executor, provider, _ = env
    provider.add(FAST, plan(), json_reply({"facts": [], "episode_summary": "противоречие"}))
    run = await run_once(session_factory, executor, "Квартира от 10 до 5 млн")
    assert run.status == "needs_input"
    assert MAIN not in provider.models_called()


async def test_mortgage_with_analyst_tools(
    env: tuple[RunExecutor, ScriptedProvider, AgentDeps],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    executor, provider, _ = env
    captured: dict[str, Any] = {}

    def writer(model: str, request: ChatRequest) -> ChatResult:
        facts = request.messages[-1]["content"]
        captured["facts"] = facts
        payment = facts.split("платёж в месяц (#3): ")[1].split(" ₽")[0]
        return text_reply(
            f"Для [#3] за 6 450 000 ₽ при ставке 18% на 20 лет платёж — {payment} ₽ в месяц."
        )

    provider.add(FAST, plan("mortgage", skills=["mortgage-calculation"]), MEMORY)
    provider.add(
        MAIN,
        SEARCH_CALL,
        tool_reply("mortgage_calc", {"apartment_id": 3, "down_payment_percent": 20}),
        text_reply("Готово: посчитан платёж"),
        writer,
    )
    provider.add(VALIDATOR, APPROVE)

    run = await run_once(session_factory, executor, STUDIO_QUERY + " и посчитай ипотеку")
    assert run.status == "succeeded", run.error_message
    nodes = [n.node for n in await nodes_of(session_factory, run.id)]
    assert nodes == [
        "load_context",
        "planner",
        "search_agent",
        "analyst",
        "writer",
        "validator",
        "memory",
    ]
    assert "переплата (#3)" in captured["facts"]
    analyst_request = provider.calls[2][1]
    assert {t.name for t in analyst_request.tools} >= {"mortgage_calc", "run_python"}


async def test_transient_llm_failure_retries_the_node(
    env: tuple[RunExecutor, ScriptedProvider, AgentDeps],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    executor, provider, _ = env
    provider.add(FAST, LLMUnavailableError(), plan(), MEMORY)
    provider.add(MAIN, SEARCH_CALL, text_reply(GOOD_ANSWER))
    provider.add(VALIDATOR, APPROVE)

    run = await run_once(session_factory, executor, STUDIO_QUERY)
    assert run.status == "succeeded"
    planner_runs = [n for n in await nodes_of(session_factory, run.id) if n.node == "planner"]
    assert [(n.attempt, n.status) for n in planner_runs] == [(1, "failed"), (2, "succeeded")]
    assert planner_runs[0].error == "llm_unavailable"


async def test_llm_down_fails_the_run(
    env: tuple[RunExecutor, ScriptedProvider, AgentDeps],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    executor, provider, _ = env
    provider.add(FAST, LLMUnavailableError(), LLMUnavailableError())
    run = await run_once(session_factory, executor, STUDIO_QUERY)
    assert (run.status, run.error_code) == ("failed", "llm_unavailable")
    async with session_factory() as session:
        reply = await session.scalar(
            select(Message.content).where(Message.run_id == run.id, Message.role == "assistant")
        )
    assert reply is not None and reply.startswith("Не удалось обработать запрос")


async def test_cancel_running_run(
    env: tuple[RunExecutor, ScriptedProvider, AgentDeps],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    executor, provider, _ = env
    user_id, chat_id = await make_user_and_chat(session_factory)
    run_id = await submit(session_factory, user_id, chat_id, STUDIO_QUERY)
    run = await claim(session_factory)

    def cancel_then_plan(model: str, request: ChatRequest) -> ChatResult:
        return plan()

    provider.add(FAST, cancel_then_plan)
    async with session_factory() as session, session.begin():
        current = await session.get(Run, run_id)
        assert current is not None
        await queue.request_cancel(session, current)
    await executor.execute(run)
    async with session_factory() as session:
        stored = await session.get(Run, run_id)
        assert stored is not None and stored.status == "cancelled"
    assert provider.calls == []  # stopped before the first node


async def test_lease_lost_mid_run_writes_nothing(
    env: tuple[RunExecutor, ScriptedProvider, AgentDeps],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    executor, provider, _ = env
    user_id, chat_id = await make_user_and_chat(session_factory)
    run_id = await submit(session_factory, user_id, chat_id, STUDIO_QUERY)
    run = await claim(session_factory)

    async def steal() -> None:
        async with session_factory() as session, session.begin():
            await session.execute(update(Run).where(Run.id == run_id).values(lease_owner="w2"))

    def plan_and_steal(model: str, request: ChatRequest) -> ChatResult:
        asyncio.get_running_loop().create_task(steal())
        return plan()

    provider.add(FAST, plan_and_steal)
    provider.add(MAIN, SEARCH_CALL)
    await executor.execute(run)
    async with session_factory() as session:
        stored = await session.get(Run, run_id)
        assert stored is not None
        assert (stored.status, stored.lease_owner, stored.result) == ("running", "w2", None)


async def test_crashed_worker_resumes_from_checkpoint(
    env: tuple[RunExecutor, ScriptedProvider, AgentDeps],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    executor, provider, deps = env
    user_id, chat_id = await make_user_and_chat(session_factory)
    run_id = await submit(session_factory, user_id, chat_id, STUDIO_QUERY)
    first = await claim(session_factory, owner="w1")
    search_started = asyncio.Event()

    async def hang() -> ChatResult:
        search_started.set()
        await asyncio.sleep(3600)
        raise AssertionError("unreachable")

    class Hanging(ScriptedProvider):
        async def chat(self, model: str, request: ChatRequest) -> ChatResult:
            if model == MAIN and not search_started.is_set():
                self.calls.append((model, request))
                return await hang()
            return await super().chat(model, request)

    hanging = Hanging()
    hanging.add(FAST, plan())
    router, _ = make_router(deps.settings, hanging)
    crashed = RunExecutor(
        AgentDeps.build(deps.settings, router, deps.registry, session_factory, deps.redis),
        owner="w1",
        checkpointer=executor._graph.checkpointer,  # type: ignore[arg-type]
    )
    task = asyncio.create_task(crashed.execute(first))
    await asyncio.wait_for(search_started.wait(), 10)
    task.cancel()  # the process "dies" in the middle of search_agent
    with pytest.raises(asyncio.CancelledError):
        await task

    async with session_factory() as session, session.begin():
        await session.execute(
            update(Run)
            .where(Run.id == run_id)
            .values(lease_expires_at=utcnow() - timedelta(seconds=1))
        )
    assert (await queue.reap_expired(session_factory)).requeued == [run_id]

    provider.add(MAIN, SEARCH_CALL, text_reply(GOOD_ANSWER))
    provider.add(VALIDATOR, APPROVE)
    provider.add(FAST, MEMORY)
    second = await claim(session_factory, owner="w1")
    assert second.attempt == 2
    await executor.execute(second)

    async with session_factory() as session:
        run = await session.get(Run, run_id)
        assert run is not None and run.status == "succeeded"
    nodes = await nodes_of(session_factory, run_id)
    assert [(n.node, n.status) for n in nodes] == [
        ("load_context", "succeeded"),
        ("planner", "succeeded"),
        ("search_agent", "failed"),  # interrupted by the crash
        ("search_agent", "succeeded"),  # resumed: planner was NOT repeated
        ("writer", "succeeded"),
        ("validator", "succeeded"),
        ("memory", "succeeded"),
    ]
    assert FAST not in provider.models_called()[:1]  # first resumed call is the search model


async def test_off_topic_uses_template_without_writer(
    env: tuple[RunExecutor, ScriptedProvider, AgentDeps],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    executor, provider, _ = env
    provider.add(FAST, plan("off_topic"), json_reply({"facts": [], "episode_summary": "оффтоп"}))
    run = await run_once(session_factory, executor, "Какая погода в Сочи?")
    assert run.status == "succeeded"
    assert run.result is not None and run.result["answer_source"] == "template"
    assert MAIN not in provider.models_called()


async def test_events_are_published(
    env: tuple[RunExecutor, ScriptedProvider, AgentDeps],
    session_factory: async_sessionmaker[AsyncSession],
    redis: Redis,
) -> None:
    executor, provider, _ = env
    provider.add(
        FAST, plan("smalltalk"), json_reply({"facts": [], "episode_summary": "приветствие"})
    )
    provider.add(MAIN, text_reply("Здравствуйте! Помогу подобрать квартиру DOGMA."))
    provider.add(VALIDATOR, APPROVE)
    user_id, chat_id = await make_user_and_chat(session_factory)
    run_id = await submit(session_factory, user_id, chat_id, "Привет!")
    pubsub = redis.pubsub()
    await pubsub.subscribe(f"run:{run_id}")
    await executor.execute(await claim(session_factory))
    events: list[dict[str, Any]] = []
    for _ in range(50):
        message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=0.2)
        if message is None:
            continue
        events.append(json.loads(message["data"]))
        if events[-1]["type"] == "run.finished":
            break
    await pubsub.aclose()
    types = [e["type"] for e in events]
    assert types[0] == "run.started" and types[-1] == "run.finished"
    assert types.count("node.started") == types.count("node.finished") == 5
