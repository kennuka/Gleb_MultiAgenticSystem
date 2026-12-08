"""Node-level tests: search agent paths, planner normalisation, memory folding."""

from collections.abc import AsyncIterator

import pytest
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.deps import AgentDeps
from app.agents.hints import extract_hints
from app.agents.nodes.memory import memory
from app.agents.nodes.planner import normalize_plan, planner
from app.agents.nodes.search import apply_hints, apply_profile, search_agent
from app.agents.state import AgentState, Plan
from app.config import Settings
from app.db.users import ChatRepository
from app.exceptions import LLMInvalidResponseError
from app.tools import default_registry
from tests.doubles import ScriptedProvider, json_reply, make_router, text_reply, tool_reply
from tests.integration.helpers import make_user_and_chat, seed_catalog

FAST, MAIN = "qwen3.5:2b", "qwen3.5:9b"


@pytest.fixture
async def deps(
    settings: Settings, session_factory: async_sessionmaker[AsyncSession], redis: Redis
) -> AsyncIterator[tuple[AgentDeps, ScriptedProvider]]:
    await seed_catalog(session_factory)
    router, provider = make_router(settings)
    yield AgentDeps.build(settings, router, default_registry(), session_factory, redis), provider


def state(message: str, **extra: object) -> AgentState:
    plan = Plan(
        intent="search",
        needs_search=True,
        needs_analysis=False,
        complexity=str(extra.pop("complexity", "complex")),  # type: ignore[arg-type]
        use_profile=bool(extra.pop("use_profile", False)),
    )
    base: AgentState = {
        "run_id": "00000000-0000-0000-0000-000000000001",
        "user_id": "00000000-0000-0000-0000-000000000002",
        "session_id": "00000000-0000-0000-0000-000000000003",
        "message": message,
        "plan": plan.model_dump(),
        "facts": [],
        "complexes": ["МКР Самолёт"],
        "cities": ["Краснодар"],
    }
    base.update(extra)  # type: ignore[typeddict-item]
    return base


def test_apply_hints_and_profile() -> None:
    hints = extract_hints("студия, метр не дороже 200 тысяч")
    merged = apply_hints({"max_price": 200_000, "rooms": 1}, hints)
    assert merged == {"rooms": 0, "max_price_per_sqm": 200_000}
    filled, used = apply_profile(
        {"rooms": 2}, {"budget_max": "9000000", "rooms": "1", "family": "2 детей"}
    )
    assert filled == {"rooms": 2, "max_price": 9_000_000}
    assert used == ["max_price"]
    assert apply_profile({}, {"min_area": "около сорока"}) == ({}, [])


async def test_simple_query_escalates_from_fast_to_main(
    deps: tuple[AgentDeps, ScriptedProvider],
) -> None:
    agent_deps, provider = deps
    provider.add(FAST, text_reply("студия"), tool_reply("search_apartments", "oops"))  # type: ignore[arg-type]
    provider.add(MAIN, tool_reply("search_apartments", {"rooms": 0}))
    update = await search_agent(state("студия", complexity="simple"), agent_deps)
    assert provider.models_called() == [FAST, FAST, MAIN]
    assert update["search"]["status"] == "ok"
    repair = provider.calls[1][1].messages[-1]["content"]
    assert "Нужно вызвать инструмент" in repair


async def test_invalid_arguments_get_one_repair(deps: tuple[AgentDeps, ScriptedProvider]) -> None:
    agent_deps, provider = deps
    provider.add(
        MAIN,
        tool_reply("search_apartments", {"max_price": 7}),  # not rubles
        tool_reply("search_apartments", {"max_price": 7_000_000}),
    )
    update = await search_agent(state("что-нибудь недорогое"), agent_deps)
    assert update["search"]["filters"]["max_price"] == 7_000_000
    tool_message = provider.calls[1][1].messages[-1]
    assert tool_message["role"] == "tool" and "рублях" in tool_message["content"]


async def test_gives_up_after_repairs(deps: tuple[AgentDeps, ScriptedProvider]) -> None:
    agent_deps, provider = deps
    provider.add(MAIN, text_reply("нет"), tool_reply("unknown_tool", {}))
    with pytest.raises(LLMInvalidResponseError):
        await search_agent(state("что-нибудь"), agent_deps)


@pytest.mark.parametrize(
    ("reason", "status"),
    [
        ("clarification_needed", "clarification"),
        ("contradiction", "contradiction"),
        ("off_topic", "off_topic"),
    ],
)
async def test_reply_without_search(
    deps: tuple[AgentDeps, ScriptedProvider], reason: str, status: str
) -> None:
    agent_deps, provider = deps
    provider.add(
        MAIN, tool_reply("reply_without_search", {"reason": reason, "message": "Какой бюджет?"})
    )
    update = await search_agent(state("квартиру"), agent_deps)
    assert update["search"] == {"status": status, "message": "Какой бюджет?"}


async def test_model_range_error_is_contradiction(deps: tuple[AgentDeps, ScriptedProvider]) -> None:
    agent_deps, provider = deps
    provider.add(MAIN, tool_reply("search_apartments", {"min_area": 80, "max_area": 40}))
    update = await search_agent(state("большую, но маленькую"), agent_deps)
    assert update["search"]["status"] == "contradiction"


async def test_profile_fills_budget(deps: tuple[AgentDeps, ScriptedProvider]) -> None:
    agent_deps, provider = deps
    provider.add(MAIN, tool_reply("search_apartments", {"rooms": 0}))
    update = await search_agent(
        state("студию под мой бюджет", use_profile=True, profile={"budget_max": "6500000"}),
        agent_deps,
    )
    assert update["search"]["filters"]["max_price"] == 6_500_000
    assert update["search"]["profile_used"] == ["max_price"]
    assert "budget_max=6500000" in provider.calls[0][1].messages[0]["content"]


def test_normalize_plan_is_consistent() -> None:
    known = {"apartment-search", "market-analysis", "clarification"}
    smalltalk_with_numbers = Plan(
        intent="smalltalk",
        needs_search=False,
        needs_analysis=False,
        complexity="simple",
        use_profile=False,
    )
    fixed = normalize_plan(smalltalk_with_numbers, "привет, двушка до 9 млн", known)
    assert (fixed.intent, fixed.needs_search) == ("search", True)
    assert fixed.skills == ["apartment-search", "clarification"]
    market = Plan(
        intent="market",
        needs_search=True,
        needs_analysis=False,
        complexity="simple",
        use_profile=False,
        skills=["bogus"],
    )
    fixed = normalize_plan(market, "сколько стоит метр в Самолёте", known)
    assert (fixed.needs_search, fixed.needs_analysis, fixed.skills) == (
        False,
        True,
        ["market-analysis"],
    )


async def test_planner_falls_back_to_default_plan(deps: tuple[AgentDeps, ScriptedProvider]) -> None:
    agent_deps, provider = deps
    provider.add(FAST, text_reply("не JSON"), text_reply("опять не JSON"))
    update = await planner(state("что-то"), agent_deps)
    assert update["plan"]["intent"] == "search"
    assert "по умолчанию" in update["plan"]["reasoning"]


async def test_memory_folds_old_turns(
    deps: tuple[AgentDeps, ScriptedProvider], session_factory: async_sessionmaker[AsyncSession]
) -> None:
    agent_deps, provider = deps
    user_id, chat_id = await make_user_and_chat(session_factory)
    async with session_factory() as session, session.begin():
        for i in range(agent_deps.settings.short_term_window + 4):
            await ChatRepository(session).add_message(
                chat_id, "user" if i % 2 == 0 else "assistant", f"реплика {i}"
            )
    provider.add(
        FAST,
        json_reply({"facts": [], "episode_summary": "диалог"}),
        text_reply("<think>x</think>Ищет студию."),
    )
    current = state("ок", answer="Готово", answer_source="writer")
    current["user_id"], current["session_id"] = str(user_id), str(chat_id)
    from tests.integration.test_memory import make_run

    current["run_id"] = str(await make_run(session_factory, user_id, chat_id))
    update = await memory(current, agent_deps)
    assert update["memory_report"]["summary_folded"] == 4
    context = await agent_deps.short_term.load(chat_id)
    assert context.summary == "Ищет студию."
    assert update["answer"] == "Готово"
