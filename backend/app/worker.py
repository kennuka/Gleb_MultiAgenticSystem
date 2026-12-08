"""Worker process: claims queued runs and executes the agent graph.

    python -m app.worker

Concurrency: up to WORKER_CONCURRENCY runs at once (asyncio tasks). Each run holds a
lease renewed by a heartbeat; a reaper returns expired leases to the queue. New runs wake
the worker through LISTEN/NOTIFY, with polling as a fallback.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import socket
import uuid
from datetime import timedelta

import asyncpg
from prometheus_client import start_http_server
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.agents.deps import AgentDeps
from app.config import Settings, get_settings
from app.core import metrics
from app.core.logging import configure_logging
from app.core.telemetry import setup_telemetry
from app.db.models import EvalRun, Run, utcnow
from app.db.repository import ApartmentRepository
from app.db.session import create_engine, create_session_factory
from app.llm.router import build_router
from app.orchestration import queue
from app.orchestration.engine import RunContext, RunExecutor, current_run
from app.orchestration.fsm import LeaseLostError
from app.tools import default_registry

logger = logging.getLogger("app.worker")


class Worker:
    def __init__(
        self,
        settings: Settings,
        executor: RunExecutor,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        owner: str,
    ) -> None:
        self._settings = settings
        self._executor = executor
        self._session_factory = session_factory
        self._owner = owner
        self._wakeup = asyncio.Event()
        self._stopping = asyncio.Event()
        self._active: dict[uuid.UUID, asyncio.Task[None]] = {}

    def wake(self, *_: object) -> None:
        self._wakeup.set()

    def stop(self) -> None:
        self._stopping.set()
        self._wakeup.set()

    async def run_forever(self) -> None:
        reaper = asyncio.create_task(self._reaper_loop())
        try:
            while not self._stopping.is_set():
                if len(self._active) < self._settings.worker_concurrency:
                    run = await queue.claim(
                        self._session_factory,
                        owner=self._owner,
                        lease_seconds=self._settings.lease_seconds,
                    )
                    if run is not None:
                        self._start(run)
                        continue
                self._wakeup.clear()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(
                        self._wakeup.wait(), self._settings.worker_poll_interval_seconds
                    )
        finally:
            reaper.cancel()
            await self._drain()

    def _start(self, run: Run) -> None:
        task = asyncio.create_task(self._execute(run), name=f"run-{run.id}")
        self._active[run.id] = task
        metrics.RUNS_IN_PROGRESS.set(len(self._active))

        def done(_: asyncio.Task[None]) -> None:
            self._active.pop(run.id, None)
            metrics.RUNS_IN_PROGRESS.set(len(self._active))
            self._wakeup.set()

        task.add_done_callback(done)

    async def _execute(self, run: Run) -> None:
        execution = asyncio.create_task(self._executor.execute(run))
        heartbeat = asyncio.create_task(self._heartbeat(run.id, execution))
        try:
            await execution
        except LeaseLostError:
            metrics.LEASES_LOST.inc()
        except asyncio.CancelledError:
            logger.warning("run task cancelled", extra={"run_id": str(run.id)})
        except Exception:
            logger.exception("unexpected error while executing run", extra={"run_id": str(run.id)})
        finally:
            heartbeat.cancel()

    async def _heartbeat(self, run_id: uuid.UUID, execution: asyncio.Task[None]) -> None:
        interval = max(self._settings.lease_seconds / 3, 1)
        while not execution.done():
            await asyncio.sleep(interval)
            try:
                alive = await queue.heartbeat(
                    self._session_factory,
                    run_id,
                    owner=self._owner,
                    lease_seconds=self._settings.lease_seconds,
                )
            except Exception:
                logger.exception("heartbeat failed", extra={"run_id": str(run_id)})
                continue
            if not alive and not execution.done():
                logger.warning("lease lost, cancelling execution", extra={"run_id": str(run_id)})
                ctx = _context_of(execution)
                if ctx is not None:
                    ctx.lease_lost = True
                execution.cancel()
                return

    async def _reaper_loop(self) -> None:
        while True:
            try:
                result = await queue.reap_expired(self._session_factory)
                if result.requeued:
                    metrics.RUNS_REQUEUED.inc(len(result.requeued))
                    logger.warning(
                        "expired leases requeued", extra={"runs": [str(r) for r in result.requeued]}
                    )
                    self._wakeup.set()
                if result.failed:
                    metrics.RUNS_TOTAL.labels(status="failed").inc(len(result.failed))
                async with self._session_factory() as session:
                    metrics.QUEUE_DEPTH.set(await queue.queue_depth(session))
            except Exception:
                logger.exception("reaper iteration failed")
            await asyncio.sleep(self._settings.lease_seconds / 2)

    async def _drain(self) -> None:
        if not self._active:
            return
        logger.info("waiting for active runs", extra={"active": len(self._active)})
        _, pending = await asyncio.wait(self._active.values(), timeout=30)
        for task in pending:
            task.cancel()  # leases expire and the runs return to the queue


def _context_of(task: asyncio.Task[None]) -> RunContext | None:
    try:
        return task.get_context().get(current_run)
    except AttributeError:  # pragma: no cover - Python < 3.12
        return None


async def _listen(settings: Settings, worker: Worker) -> asyncpg.Connection:
    connection: asyncpg.Connection = await asyncpg.connect(settings.sync_database_url)
    await connection.add_listener("runs_queued", worker.wake)
    return connection


async def _gauges_loop(session_factory: async_sessionmaker[AsyncSession], deps: AgentDeps) -> None:
    last_prune = utcnow() - timedelta(days=1)
    while True:
        try:
            async with session_factory() as session:
                counts = await ApartmentRepository(session).count_by_status()
                metrics.CATALOG_AVAILABLE.set(counts.get("available", 0))
                latest = await session.scalar(
                    select(EvalRun).order_by(EvalRun.created_at.desc()).limit(1)
                )
            if latest is not None:
                model = str(latest.models.get("main", "unknown"))
                for name, value in latest.metrics.items():
                    if isinstance(value, int | float):
                        metrics.EVAL_SCORE.labels(metric=name, model=model).set(value)
            if utcnow() - last_prune > timedelta(days=1):
                pruned = await deps.long_term.prune_episodes(deps.settings.episode_retention_days)
                logger.info("old episodes pruned", extra={"count": pruned})
                last_prune = utcnow()
        except Exception:
            logger.exception("gauge refresh failed")
        await asyncio.sleep(30)


async def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level, service=f"{settings.service_name}-worker")
    engine: AsyncEngine = create_engine(settings)
    shutdown_telemetry = setup_telemetry(settings, f"{settings.service_name}-worker", engine=engine)
    start_http_server(settings.worker_metrics_port)
    session_factory = create_session_factory(engine)
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    router, closables = build_router(settings)
    deps = AgentDeps.build(settings, router, default_registry(), session_factory, redis)
    owner = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:6]}"

    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    async with AsyncPostgresSaver.from_conn_string(settings.sync_database_url) as checkpointer:
        executor = RunExecutor(deps, owner=owner, checkpointer=checkpointer)
        worker = Worker(settings, executor, session_factory, owner=owner)
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, worker.stop)
        listener = await _listen(settings, worker)
        gauges = asyncio.create_task(_gauges_loop(session_factory, deps))
        logger.info(
            "worker started", extra={"owner": owner, "concurrency": settings.worker_concurrency}
        )
        try:
            await worker.run_forever()
        finally:
            gauges.cancel()
            await listener.close()
            for closable in closables:
                await closable.aclose()
            await redis.aclose()
            await engine.dispose()
            shutdown_telemetry()
            logger.info("worker stopped")


if __name__ == "__main__":
    asyncio.run(main())
