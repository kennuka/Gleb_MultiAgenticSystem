"""Runs: start (queue), inspect trajectory, stream events (SSE), cancel, rate."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator

from fastapi import APIRouter, Query, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser, RedisDep, SessionDep, SettingsDep
from app.core import metrics
from app.db.models import NodeRun, Run, RunFeedback, RunStatus
from app.db.users import ChatRepository
from app.exceptions import ConflictError, NotFoundError
from app.orchestration import queue
from app.orchestration.events import subscribe
from app.orchestration.fsm import TERMINAL_RUN_STATUSES
from app.schemas.runs import FeedbackIn, NodeRunOut, RunCreate, RunDetail, RunOut

router = APIRouter(tags=["runs"])
TERMINAL = {s.value for s in TERMINAL_RUN_STATUSES}


async def _own_run(session: AsyncSession, run_id: uuid.UUID, user_id: uuid.UUID) -> Run:
    run = await session.scalar(select(Run).where(Run.id == run_id, Run.user_id == user_id))
    if run is None:
        raise NotFoundError("Запуск")
    return run


async def _detail(session: AsyncSession, run: Run) -> RunDetail:
    nodes = (
        await session.scalars(select(NodeRun).where(NodeRun.run_id == run.id).order_by(NodeRun.seq))
    ).all()
    feedback = await session.get(RunFeedback, run.id)
    return RunDetail(
        **RunOut.model_validate(run).model_dump(exclude={"feedback_score"}),
        feedback_score=feedback.score if feedback else None,
        node_runs=[NodeRunOut.model_validate(n) for n in nodes],
    )


@router.post(
    "/sessions/{session_id}/runs",
    response_model=RunOut,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Отправить сообщение: создаёт Run в очереди",
    responses={409: {"description": "В диалоге уже выполняется запрос"}},
)
async def create_run(
    session_id: uuid.UUID,
    body: RunCreate,
    user: CurrentUser,
    session: SessionDep,
    settings: SettingsDep,
) -> RunOut:
    if await ChatRepository(session).get_session(session_id, user.id) is None:
        raise NotFoundError("Диалог")
    run = await queue.enqueue(
        session,
        user_id=user.id,
        session_id=session_id,
        message=body.message,
        max_attempts=settings.run_max_attempts,
    )
    await session.flush()
    await session.refresh(run)
    metrics.RUNS_SUBMITTED.inc()
    return RunOut.model_validate(run)


@router.get("/runs", response_model=list[RunOut], summary="Мои последние запуски")
async def list_runs(
    user: CurrentUser,
    session: SessionDep,
    session_id: uuid.UUID | None = None,
    limit: int = Query(default=20, ge=1, le=100),
) -> list[RunOut]:
    statement = select(Run).where(Run.user_id == user.id)
    if session_id is not None:
        statement = statement.where(Run.session_id == session_id)
    runs = (await session.scalars(statement.order_by(Run.created_at.desc()).limit(limit))).all()
    return [RunOut.model_validate(r) for r in runs]


@router.get("/runs/{run_id}", response_model=RunDetail, summary="Run с траекторией (NodeRun)")
async def get_run(run_id: uuid.UUID, user: CurrentUser, session: SessionDep) -> RunDetail:
    return await _detail(session, await _own_run(session, run_id, user.id))


@router.post("/runs/{run_id}/cancel", response_model=RunOut, summary="Отменить запуск")
async def cancel_run(run_id: uuid.UUID, user: CurrentUser, session: SessionDep) -> RunOut:
    run = await _own_run(session, run_id, user.id)
    if run.status in TERMINAL:
        raise ConflictError("run_finished", "Запуск уже завершён")
    await queue.request_cancel(session, run)
    await session.flush()
    await session.refresh(run)
    return RunOut.model_validate(run)


@router.post(
    "/runs/{run_id}/feedback",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Оценка ответа пользователем (👍 = 1, 👎 = -1)",
)
async def feedback(
    run_id: uuid.UUID, body: FeedbackIn, user: CurrentUser, session: SessionDep
) -> None:
    run = await _own_run(session, run_id, user.id)
    if run.status not in (RunStatus.SUCCEEDED.value, RunStatus.NEEDS_INPUT.value):
        raise ConflictError("run_not_answered", "Оценить можно только завершённый ответ")
    await session.execute(
        pg_insert(RunFeedback)
        .values(run_id=run.id, score=body.score, comment=body.comment)
        .on_conflict_do_update(
            index_elements=[RunFeedback.run_id], set_={"score": body.score, "comment": body.comment}
        )
    )
    metrics.FEEDBACK.labels(score=str(body.score)).inc()


@router.get(
    "/runs/{run_id}/events",
    summary="Server-Sent Events: прогресс NodeRun и завершение Run",
    response_class=StreamingResponse,
)
async def run_events(
    run_id: uuid.UUID, request: Request, user: CurrentUser, redis: RedisDep
) -> StreamingResponse:
    session_factory = request.app.state.session_factory
    async with session_factory() as session:
        run = await _own_run(session, run_id, user.id)
        snapshot = await _detail(session, run)

    async def stream() -> AsyncIterator[str]:
        yield _sse("snapshot", snapshot.model_dump(mode="json"))
        if snapshot.status in TERMINAL:
            return
        events = subscribe(redis, run_id)
        try:
            # Re-read after subscribing so an event between snapshot and SUBSCRIBE is not lost.
            async with session_factory() as session:
                fresh = await session.get(Run, run_id)
                if fresh is not None and fresh.status in TERMINAL:
                    yield _sse("run.finished", {"status": fresh.status})
                    return
            async for event in events:
                if await request.is_disconnected():
                    return
                if event is None:
                    yield ": keep-alive\n\n"
                    continue
                yield _sse(str(event.get("type", "message")), event)
                if event.get("type") == "run.finished":
                    return
        except asyncio.CancelledError:
            return
        finally:
            await events.aclose()  # type: ignore[attr-defined]

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _sse(event: str, data: object) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"
