"""Catalog synchronisation guarded by a Postgres advisory lock; bumps the catalog version."""

from __future__ import annotations

import logging

from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.config import Settings
from app.db.models import SyncStatus
from app.parser.client import DogmaApiClient
from app.parser.service import CatalogCollector
from app.services.sync import SyncReport, SyncService

logger = logging.getLogger(__name__)

SYNC_LOCK_KEY = 7_316_001
CATALOG_VERSION_KEY = "catalog:version"


class SyncAlreadyRunningError(Exception):
    pass


async def catalog_version(redis: Redis) -> int:
    value = await redis.get(CATALOG_VERSION_KEY)
    return int(value) if value is not None else 0


async def sync_catalog(
    settings: Settings,
    engine: AsyncEngine,
    session_factory: async_sessionmaker[AsyncSession],
    redis: Redis,
    *,
    city_ids: list[int],
    max_pages: int | None = None,
    max_lots: int | None = None,
    page_size: int | None = None,
) -> tuple[SyncReport, int]:
    """Run one sync; at most one sync runs at a time across all processes.

    Returns the report and the number of HTTP requests made to the source.
    """
    async with engine.connect() as lock_connection:
        acquired = await lock_connection.scalar(select(func.pg_try_advisory_lock(SYNC_LOCK_KEY)))
        if not acquired:
            raise SyncAlreadyRunningError()
        try:
            async with DogmaApiClient(settings) as client:
                collector = CatalogCollector(
                    client,
                    site_url=settings.parser_site_url,
                    page_size=page_size or settings.parser_page_size,
                    concurrency=settings.parser_concurrency,
                )
                report = await SyncService(collector, session_factory).run(
                    city_ids, max_pages=max_pages, max_lots=max_lots
                )
                requests_made = client.requests_made
            if report.status is not SyncStatus.FAILED:
                version = await redis.incr(CATALOG_VERSION_KEY)
                logger.info("catalog version bumped", extra={"catalog_version": version})
            return report, requests_made
        finally:
            await lock_connection.scalar(select(func.pg_advisory_unlock(SYNC_LOCK_KEY)))
            await lock_connection.commit()
