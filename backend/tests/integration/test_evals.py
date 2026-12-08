import json
from collections.abc import AsyncIterator

import pytest
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.deps import AgentDeps
from app.config import Settings
from app.db.models import EvalCase, EvalRun
from app.evals.runner import (
    CaseSpec,
    aggregate,
    comparison_report,
    filters_match,
    load_dataset,
    markdown_report,
    run_model_comparison,
    run_system_eval,
)
from app.tools import default_registry
from tests.doubles import ScriptedProvider, json_reply, make_router, text_reply
from tests.integration.helpers import seed_catalog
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
)


def test_dataset_is_well_formed() -> None:
    cases = load_dataset()
    assert len(cases) >= 30
    assert len({c.id for c in cases}) == len(cases)
    assert {c.expected_status for c in cases} == {"succeeded", "needs_input"}
    intents = {c.expected_intent for c in cases}
    assert {"search", "mortgage", "market", "smalltalk", "off_topic"} <= intents
    assert load_dataset(tags={"contradiction"}, limit=1)[0].expected_status == "needs_input"


def test_filters_match_rules() -> None:
    assert filters_match(
        {"complex_name": "Самолёт", "max_price": 7_000_000},
        {"complex_name": "МКР Самолёт", "max_price": 7000000},
    )
    assert filters_match({"city": "краснодар"}, {"city": "Краснодар"})
    assert not filters_match({"rooms": 0}, {"rooms": 1})
    assert not filters_match({"rooms": 0}, None)
    assert filters_match({}, None)


@pytest.fixture
async def deps(
    settings: Settings, session_factory: async_sessionmaker[AsyncSession], redis: Redis
) -> AsyncIterator[tuple[AgentDeps, ScriptedProvider]]:
    await seed_catalog(session_factory)
    router, provider = make_router(settings)
    yield AgentDeps.build(settings, router, default_registry(), session_factory, redis), provider


async def test_system_eval_scores_and_persists(
    deps: tuple[AgentDeps, ScriptedProvider], session_factory: async_sessionmaker[AsyncSession]
) -> None:
    agent_deps, provider = deps
    cases = [
        CaseSpec(
            "s1",
            STUDIO_QUERY,
            "search",
            {"rooms": 0, "max_price": 7_000_000, "complex_name": "Самолёт"},
            "succeeded",
            ["search"],
        ),
        CaseSpec("s2", "Квартира от 10 до 5 млн", "search", {}, "needs_input", ["contradiction"]),
    ]
    provider.add(
        FAST, plan(), MEMORY, plan(), json_reply({"facts": [], "episode_summary": "противоречие"})
    )
    provider.add(MAIN, SEARCH_CALL, text_reply(GOOD_ANSWER))
    provider.add(VALIDATOR, APPROVE)
    provider.add(
        "gemma4:e4b-it-qat",
        json_reply({"relevance": 5, "faithfulness": 5, "helpfulness": 4, "comment": ""}),
    )
    provider.add(
        "gemma4:e4b-it-qat",
        json_reply({"relevance": 4, "faithfulness": 5, "helpfulness": 4, "comment": ""}),
    )

    eval_id, metrics, results = await run_system_eval(agent_deps, cases, use_judge=True)

    assert [r.passed for r in results] == [True, True]
    assert metrics["pass_rate"] == 1.0
    assert metrics["filter_accuracy"] == 1.0
    assert metrics["judge_mean"] > 4
    assert results[0].steps == 6
    async with session_factory() as session:
        stored = await session.get(EvalRun, eval_id)
        assert stored is not None and stored.models["validator"] == "gemma4:e4b-it-qat"
        rows = (
            await session.scalars(select(EvalCase).where(EvalCase.eval_run_id == eval_id))
        ).all()
        assert {r.case_id for r in rows} == {"s1", "s2"}
    report = markdown_report(metrics, results, stored.models)
    assert "| s1 | ✅" in report


async def test_model_comparison(deps: tuple[AgentDeps, ScriptedProvider]) -> None:
    agent_deps, provider = deps
    provider.add("model-a", SEARCH_CALL)
    provider.add("model-b", text_reply("не умею"), text_reply("всё ещё не умею"))
    cases = [CaseSpec("s1", STUDIO_QUERY, "search", {"rooms": 0}, "succeeded", ["search"])]

    def deps_for(model: str) -> AgentDeps:
        router, _ = make_router(
            agent_deps.settings.model_copy(update={"llm_main_model": model}), provider
        )
        return AgentDeps.build(
            router=router,
            settings=router._settings,
            registry=agent_deps.registry,
            session_factory=agent_deps.session_factory,
            redis=agent_deps.redis,
        )

    table = await run_model_comparison(deps_for, ["model-a", "model-b"], cases)
    assert table["model-a"]["tool_call_validity"] == 1.0
    assert table["model-a"]["filter_accuracy"] == 1.0
    assert table["model-b"]["tool_call_validity"] == 0.0
    assert "`model-a`" in comparison_report(table)


def test_aggregate_empty() -> None:
    assert aggregate([])["cases"] == 0
    assert json.dumps(aggregate([]))
