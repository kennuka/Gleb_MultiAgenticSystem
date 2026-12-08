"""Fixtures shared by orchestration tests."""

from collections.abc import AsyncIterator

import pytest
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.deps import AgentDeps
from app.config import Settings
from app.orchestration.engine import RunExecutor
from app.tools import default_registry
from tests.doubles import ScriptedProvider, make_router
from tests.integration.helpers import seed_catalog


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
