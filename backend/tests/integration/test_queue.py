import asyncio
import uuid
from datetime import timedelta

import asyncpg
import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.db.models import Message, NodeRun, Run, RunStatus, utcnow
from app.exceptions import ConflictError
from app.orchestration import queue
from app.orchestration.fsm import IllegalTransitionError, LeaseLostError, transition_run
from tests.integration.helpers import claim, make_user_and_chat, submit


async def test_enqueue_names_session_and_blocks_second_active_run(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id, chat_id = await make_user_and_chat(session_factory)
    run_id = await submit(session_factory, user_id, chat_id, "Найди студию в Самолёте до 7 млн")
    async with session_factory() as session:
        run = await session.get(Run, run_id)
        assert run is not None and run.status == "queued"
        message = await session.scalar(select(Message).where(Message.run_id == run_id))
        assert message is not None and message.role == "user"
    with pytest.raises(ConflictError) as info:
        await submit(session_factory, user_id, chat_id, "ещё")
    assert info.value.code == "run_in_progress"


async def test_concurrent_claims_never_take_the_same_run(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    ids = set()
    for _ in range(5):
        user_id, chat_id = await make_user_and_chat(session_factory)
        ids.add(await submit(session_factory, user_id, chat_id, "x"))
    claimed = await asyncio.gather(
        *(queue.claim(session_factory, owner=f"w{i}", lease_seconds=60) for i in range(8))
    )
    taken = [run.id for run in claimed if run is not None]
    assert len(taken) == len(set(taken)) == 5
    assert set(taken) == ids
    assert all(run.attempt == 1 for run in claimed if run is not None)


async def test_heartbeat_and_lease_ownership(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id, chat_id = await make_user_and_chat(session_factory)
    await submit(session_factory, user_id, chat_id, "x")
    run = await claim(session_factory, owner="w1")
    assert await queue.heartbeat(session_factory, run.id, owner="w1", lease_seconds=60)
    assert not await queue.heartbeat(session_factory, run.id, owner="w2", lease_seconds=60)
    async with session_factory() as session, session.begin():
        with pytest.raises(LeaseLostError):
            await transition_run(
                session, run.id, RunStatus.RUNNING, RunStatus.SUCCEEDED, owner="w2"
            )
    async with session_factory() as session, session.begin():
        with pytest.raises(IllegalTransitionError):
            await transition_run(session, run.id, RunStatus.QUEUED, RunStatus.RUNNING)


async def test_reaper_requeues_then_fails(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id, chat_id = await make_user_and_chat(session_factory)
    run_id = await submit(session_factory, user_id, chat_id, "x")
    async with session_factory() as session, session.begin():
        await session.execute(update(Run).where(Run.id == run_id).values(max_attempts=2))
    for attempt in (1, 2):
        run = await claim(session_factory, owner=f"w{attempt}")
        assert run.attempt == attempt
        async with session_factory() as session, session.begin():
            session.add(NodeRun(run_id=run_id, node="planner", seq=attempt, status="running"))
            await session.execute(
                update(Run)
                .where(Run.id == run_id)
                .values(lease_expires_at=utcnow() - timedelta(seconds=1))
            )
        result = await queue.reap_expired(session_factory)
        if attempt == 1:
            assert result.requeued == [run_id]
        else:
            assert result.failed == [run_id]
    async with session_factory() as session:
        run = await session.get(Run, run_id)
        assert run is not None
        assert (run.status, run.error_code) == ("failed", "lease_expired")
        statuses = (
            await session.scalars(select(NodeRun.error).where(NodeRun.run_id == run_id))
        ).all()
        assert statuses == ["worker_lost", "worker_lost"]
        messages = (
            await session.scalars(select(Message.role).where(Message.run_id == run_id))
        ).all()
        assert sorted(messages) == ["assistant", "user"]


async def test_claim_closes_stale_node_runs(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id, chat_id = await make_user_and_chat(session_factory)
    run_id = await submit(session_factory, user_id, chat_id, "x")
    await claim(session_factory)
    async with session_factory() as session, session.begin():
        session.add(NodeRun(run_id=run_id, node="planner", seq=1, status="running"))
        await session.execute(
            update(Run)
            .where(Run.id == run_id)
            .values(lease_expires_at=utcnow() - timedelta(seconds=1))
        )
    await queue.reap_expired(session_factory)
    await claim(session_factory, owner="w2")
    async with session_factory() as session:
        node = await session.scalar(select(NodeRun).where(NodeRun.run_id == run_id))
        assert node is not None and node.status == "failed"


async def test_cancel_queued_run(session_factory: async_sessionmaker[AsyncSession]) -> None:
    user_id, chat_id = await make_user_and_chat(session_factory)
    run_id = await submit(session_factory, user_id, chat_id, "x")
    async with session_factory() as session, session.begin():
        run = await session.get(Run, run_id)
        assert run is not None
        await queue.request_cancel(session, run)
    async with session_factory() as session:
        run = await session.get(Run, run_id)
        assert run is not None and run.status == "cancelled"
        assert await queue.queue_depth(session) == 0
    # the session is free again
    await submit(session_factory, user_id, chat_id, "y")


async def test_insert_notifies_workers(
    settings: Settings, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    received: asyncio.Queue[str] = asyncio.Queue()
    connection = await asyncpg.connect(settings.sync_database_url)
    await connection.add_listener("runs_queued", lambda *args: received.put_nowait(args[3]))
    try:
        user_id, chat_id = await make_user_and_chat(session_factory)
        run_id = await submit(session_factory, user_id, chat_id, "x")
        payload = await asyncio.wait_for(received.get(), timeout=5)
        assert uuid.UUID(payload) == run_id
    finally:
        await connection.close()
