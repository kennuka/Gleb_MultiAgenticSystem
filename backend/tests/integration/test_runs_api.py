import asyncio
import json
from collections.abc import AsyncIterator

import httpx
import pytest
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine

from app.agents.deps import AgentDeps
from app.config import Settings
from app.main import create_app
from app.orchestration.engine import RunExecutor
from app.tools import default_registry
from app.worker import Worker
from tests.doubles import make_router, text_reply
from tests.integration.helpers import seed_catalog
from tests.integration.test_api import register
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


@pytest.fixture
async def stack(
    settings: Settings, engine: AsyncEngine, redis: Redis
) -> AsyncIterator[tuple[httpx.AsyncClient, Worker, object]]:
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        session_factory = app.state.session_factory
        await seed_catalog(session_factory)
        router, provider = make_router(settings)
        app.state.long_term._router = router  # embeddings through the double, not a real Ollama
        deps = AgentDeps.build(settings, router, default_registry(), session_factory, redis)
        async with AsyncPostgresSaver.from_conn_string(settings.sync_database_url) as saver:
            await saver.setup()
            executor = RunExecutor(deps, owner="api-test", checkpointer=saver)
            worker = Worker(settings, executor, session_factory, owner="api-test")
            transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                yield client, worker, provider


async def test_full_flow_register_to_result(
    stack: tuple[httpx.AsyncClient, Worker, object],
) -> None:
    client, worker, provider = stack
    provider.add(FAST, plan(), MEMORY)  # type: ignore[attr-defined]
    provider.add(MAIN, SEARCH_CALL, text_reply(GOOD_ANSWER))  # type: ignore[attr-defined]
    provider.add(VALIDATOR, APPROVE)  # type: ignore[attr-defined]

    headers = await register(client)
    chat = (await client.post("/api/v1/sessions", json={}, headers=headers)).json()
    created = await client.post(
        f"/api/v1/sessions/{chat['id']}/runs", json={"message": STUDIO_QUERY}, headers=headers
    )
    assert created.status_code == 202, created.text
    run_id = created.json()["id"]
    assert created.json()["status"] == "queued"

    busy = await client.post(
        f"/api/v1/sessions/{chat['id']}/runs", json={"message": "ещё"}, headers=headers
    )
    assert busy.status_code == 409

    task = asyncio.create_task(worker.run_forever())
    for _ in range(200):
        detail = (await client.get(f"/api/v1/runs/{run_id}", headers=headers)).json()
        if detail["status"] not in ("queued", "running"):
            break
        await asyncio.sleep(0.05)
    worker.stop()
    await asyncio.wait_for(task, 10)

    assert detail["status"] == "succeeded"
    assert detail["result"]["answer"] == GOOD_ANSWER
    assert [n["node"] for n in detail["node_runs"]][:3] == [
        "load_context",
        "planner",
        "search_agent",
    ]
    assert detail["node_runs"][2]["prompt_tokens"] > 0

    messages = (await client.get(f"/api/v1/sessions/{chat['id']}/messages", headers=headers)).json()
    assert [m["role"] for m in messages] == ["user", "assistant"]
    sessions = (await client.get("/api/v1/sessions", headers=headers)).json()
    assert sessions[0]["title"].startswith("Найди студию")

    async with client.stream("GET", f"/api/v1/runs/{run_id}/events", headers=headers) as stream:
        body = "".join([chunk async for chunk in stream.aiter_text()])
    assert body.startswith("event: snapshot")
    snapshot = json.loads(body.split("data: ", 1)[1].split("\n", 1)[0])
    assert snapshot["status"] == "succeeded"

    assert (
        await client.post(f"/api/v1/runs/{run_id}/feedback", json={"score": 1}, headers=headers)
    ).status_code == 204
    assert (await client.get(f"/api/v1/runs/{run_id}", headers=headers)).json()[
        "feedback_score"
    ] == 1
    assert (await client.post(f"/api/v1/runs/{run_id}/cancel", headers=headers)).status_code == 409

    facts = (await client.get("/api/v1/memory/facts", headers=headers)).json()
    assert facts[0]["key"] == "budget_max"
    deleted = await client.delete(f"/api/v1/memory/facts/{facts[0]['id']}", headers=headers)
    assert deleted.status_code == 204
    assert (await client.get("/api/v1/memory/facts", headers=headers)).json() == []

    listed = (await client.get("/api/v1/runs", headers=headers)).json()
    assert listed[0]["id"] == run_id

    metrics = (await client.get("/metrics/")).text
    assert "agent_runs_submitted_total" in metrics


async def test_runs_are_private_and_cancellable(
    stack: tuple[httpx.AsyncClient, Worker, object],
) -> None:
    client, _, _ = stack
    anna = await register(client, "anna2@example.com")
    boris = await register(client, "boris2@example.com")
    chat = (await client.post("/api/v1/sessions", json={}, headers=anna)).json()
    run = (
        await client.post(
            f"/api/v1/sessions/{chat['id']}/runs", json={"message": "двушка"}, headers=anna
        )
    ).json()
    assert (await client.get(f"/api/v1/runs/{run['id']}", headers=boris)).status_code == 404
    assert (
        await client.post(
            f"/api/v1/sessions/{chat['id']}/runs", json={"message": "x"}, headers=boris
        )
    ).status_code == 404
    cancelled = await client.post(f"/api/v1/runs/{run['id']}/cancel", headers=anna)
    assert cancelled.json()["status"] == "cancelled"
    feedback = await client.post(
        f"/api/v1/runs/{run['id']}/feedback", json={"score": -1}, headers=anna
    )
    assert feedback.status_code == 409
    blank = await client.post(
        f"/api/v1/sessions/{chat['id']}/runs", json={"message": "   "}, headers=anna
    )
    assert blank.status_code == 422
