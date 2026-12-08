"""Periodic catalog synchronisation (the only agent-side process with internet egress).

    python -m app.sync_daemon

Runs a sync at start if the catalog is empty, then every SYNC_INTERVAL_MINUTES. Exposes
Prometheus metrics on SYNC_METRICS_PORT.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal

from prometheus_client import start_http_server
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings, get_settings
from app.core import metrics
from app.core.logging import configure_logging
from app.core.telemetry import setup_telemetry
from app.db.models import SyncStatus, utcnow
from app.db.repository import ApartmentRepository, SyncRunRepository
from app.db.session import create_engine, create_session_factory
from app.services.catalog_sync import SyncAlreadyRunningError, sync_catalog

logger = logging.getLogger("app.sync_daemon")


async def _seconds_until_due(
    settings: Settings, session_factory: async_sessionmaker[AsyncSession]
) -> float:
    async with session_factory() as session:
        last = await SyncRunRepository(session).last_with_data()
        available = (await ApartmentRepository(session).count_by_status()).get("available", 0)
    metrics.CATALOG_AVAILABLE.set(available)
    if last is None or last.finished_at is None or available == 0:
        return 0.0
    elapsed = (utcnow() - last.finished_at).total_seconds()
    return max(settings.sync_interval_minutes * 60 - elapsed, 0.0)


async def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level, service=f"{settings.service_name}-sync")
    engine = create_engine(settings)
    shutdown_telemetry = setup_telemetry(settings, f"{settings.service_name}-sync", engine=engine)
    start_http_server(settings.sync_metrics_port)
    session_factory = create_session_factory(engine)
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    stopping = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stopping.set)
    logger.info("sync daemon started", extra={"interval_minutes": settings.sync_interval_minutes})
    try:
        while not stopping.is_set():
            delay = await _seconds_until_due(settings, session_factory)
            if delay > 0:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stopping.wait(), delay)
                continue
            try:
                report, requests_made = await sync_catalog(
                    settings,
                    engine,
                    session_factory,
                    redis,
                    city_ids=list(settings.parser_city_ids),
                    max_pages=settings.sync_max_pages,
                )
            except SyncAlreadyRunningError:
                logger.info("another sync is running, retry later")
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stopping.wait(), 60)
                continue
            except Exception:
                logger.exception("sync crashed")
                metrics.SYNC_RUNS.labels(status="crashed").inc()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stopping.wait(), 300)
                continue
            metrics.SYNC_RUNS.labels(status=report.status.value).inc()
            if report.status is SyncStatus.SUCCESS:
                metrics.SYNC_LAST_SUCCESS.set_to_current_time()
            logger.info(
                "sync cycle done",
                extra={
                    "status": report.status.value,
                    "fetched_count": report.fetched,
                    "requests": requests_made,
                },
            )
            if report.status is SyncStatus.FAILED:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stopping.wait(), 300)
    finally:
        await redis.aclose()
        await engine.dispose()
        shutdown_telemetry()
        logger.info("sync daemon stopped")


if __name__ == "__main__":
    asyncio.run(main())
