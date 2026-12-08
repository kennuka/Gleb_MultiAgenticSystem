"""Run queue on PostgreSQL: enqueue, claim (SKIP LOCKED), lease heartbeat, reaper, cancel."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Message, NodeRun, NodeRunStatus, Run, RunStatus, utcnow
from app.db.users import ChatRepository
from app.exceptions import ConflictError
from app.orchestration.fsm import transition_run

_TITLE_LENGTH = 60
LEASE_EXPIRED_MESSAGE = "Не удалось обработать запрос: обработка прервалась. Попробуйте ещё раз."


@dataclass(frozen=True, slots=True)
class ReapResult:
    requeued: list[uuid.UUID]
    failed: list[uuid.UUID]


async def enqueue(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    session_id: uuid.UUID,
    message: str,
    max_attempts: int,
) -> Run:
    """Store the user's message and a queued run in one transaction (caller commits)."""
    run = Run(
        id=uuid.uuid4(),
        user_id=user_id,
        session_id=session_id,
        input=message,
        status=RunStatus.QUEUED.value,
        max_attempts=max_attempts,
    )
    session.add(run)
    try:
        async with session.begin_nested():
            await session.flush()
    except IntegrityError as exc:
        raise ConflictError(
            "run_in_progress",
            "В этом диалоге уже выполняется запрос — дождитесь ответа или отмените его.",
        ) from exc
    chats = ChatRepository(session)
    await chats.add_message(session_id, "user", message, run_id=run.id)
    chat = await chats.get_session(session_id, user_id)
    if chat is not None and chat.title == "Новый диалог":
        chat.title = message[:_TITLE_LENGTH] + ("…" if len(message) > _TITLE_LENGTH else "")
    return run


async def claim(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    owner: str,
    lease_seconds: int,
    run_id: uuid.UUID | None = None,
) -> Run | None:
    """Take the oldest queued run (or a specific one, for in-process evaluation)."""
    now = utcnow()
    conditions = [Run.status == RunStatus.QUEUED.value]
    if run_id is not None:
        conditions.append(Run.id == run_id)
    candidate = (
        select(Run.id)
        .where(*conditions)
        .order_by(Run.created_at)
        .limit(1)
        .with_for_update(skip_locked=True)
        .scalar_subquery()
    )
    async with session_factory() as session, session.begin():
        result = await session.execute(
            update(Run)
            .where(Run.id == candidate, Run.status == RunStatus.QUEUED.value)
            .values(
                status=RunStatus.RUNNING.value,
                lease_owner=owner,
                lease_expires_at=now + timedelta(seconds=lease_seconds),
                attempt=Run.attempt + 1,
                started_at=func.coalesce(Run.started_at, now),
            )
            .returning(Run)
        )
        run = result.scalar_one_or_none()
        if run is not None:
            # NodeRuns left "running" by a dead previous owner are closed as failed.
            await session.execute(
                update(NodeRun)
                .where(NodeRun.run_id == run.id, NodeRun.status == NodeRunStatus.RUNNING.value)
                .values(status=NodeRunStatus.FAILED.value, error="worker_lost", finished_at=now)
            )
        return run


async def heartbeat(
    session_factory: async_sessionmaker[AsyncSession],
    run_id: uuid.UUID,
    *,
    owner: str,
    lease_seconds: int,
) -> bool:
    async with session_factory() as session, session.begin():
        result = await session.execute(
            update(Run)
            .where(
                Run.id == run_id,
                Run.status == RunStatus.RUNNING.value,
                Run.lease_owner == owner,
            )
            .values(lease_expires_at=utcnow() + timedelta(seconds=lease_seconds))
            .returning(Run.id)
        )
        return result.scalar_one_or_none() is not None


async def reap_expired(session_factory: async_sessionmaker[AsyncSession]) -> ReapResult:
    now = utcnow()
    async with session_factory() as session, session.begin():
        expired = select(Run.id).where(
            Run.status == RunStatus.RUNNING.value, Run.lease_expires_at < now
        )
        requeued = (
            (
                await session.execute(
                    update(Run)
                    .where(Run.id.in_(expired), Run.attempt < Run.max_attempts)
                    .values(status=RunStatus.QUEUED.value, lease_owner=None, lease_expires_at=None)
                    .returning(Run.id)
                )
            )
            .scalars()
            .all()
        )
        failed = (
            (
                await session.execute(
                    update(Run)
                    .where(Run.id.in_(expired))
                    .values(
                        status=RunStatus.FAILED.value,
                        error_code="lease_expired",
                        error_message="Обработка прервалась несколько раз подряд",
                        lease_owner=None,
                        finished_at=now,
                    )
                    .returning(Run.id)
                )
            )
            .scalars()
            .all()
        )
        touched = [*requeued, *failed]
        if touched:
            await session.execute(
                update(NodeRun)
                .where(NodeRun.run_id.in_(touched), NodeRun.status == NodeRunStatus.RUNNING.value)
                .values(status=NodeRunStatus.FAILED.value, error="worker_lost", finished_at=now)
            )
        for run_id in failed:
            run = await session.get(Run, run_id)
            if run is not None:
                session.add(
                    Message(
                        session_id=run.session_id,
                        run_id=run.id,
                        role="assistant",
                        content=LEASE_EXPIRED_MESSAGE,
                        payload={"status": RunStatus.FAILED.value, "error_code": "lease_expired"},
                    )
                )
        return ReapResult(requeued=list(requeued), failed=list(failed))


async def request_cancel(session: AsyncSession, run: Run) -> None:
    """Queued runs are cancelled at once; running runs at the next node boundary."""
    if run.status == RunStatus.QUEUED.value:
        await transition_run(
            session,
            run.id,
            RunStatus.QUEUED,
            RunStatus.CANCELLED,
            values={"finished_at": utcnow(), "cancel_requested": True},
        )
        await ChatRepository(session).add_message(
            run.session_id,
            "assistant",
            "Запрос отменён.",
            run_id=run.id,
            payload={"status": RunStatus.CANCELLED.value},
        )
    elif run.status == RunStatus.RUNNING.value:
        await session.execute(update(Run).where(Run.id == run.id).values(cancel_requested=True))


async def queue_depth(session: AsyncSession) -> int:
    value = await session.scalar(
        select(func.count()).select_from(Run).where(Run.status == RunStatus.QUEUED.value)
    )
    return int(value or 0)


async def notify_queue(session: AsyncSession) -> None:
    """Wake workers explicitly (the INSERT trigger already does it; used after requeue)."""
    await session.execute(text("SELECT pg_notify('runs_queued', '')"))
