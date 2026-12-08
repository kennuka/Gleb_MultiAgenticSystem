from collections.abc import AsyncIterator

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.config import Settings
from app.sync_daemon import _seconds_until_due
from tests.integration.helpers import seed_catalog
from tests.integration.test_api import make_client, register

PAYLOAD = {
    "status": "firing",
    "alerts": [
        {
            "status": "firing",
            "labels": {"alertname": "AgentRunFailureRateHigh", "severity": "critical"},
            "annotations": {"summary": "Доля неуспешных Run > 20%"},
            "startsAt": "2026-12-08T10:00:00Z",
            "fingerprint": "abc123",
        }
    ],
}


@pytest.fixture
async def client(settings: Settings, engine: AsyncEngine) -> AsyncIterator[httpx.AsyncClient]:
    async for c in make_client(settings, seed=False):
        yield c


async def test_alert_webhook_requires_token_and_stores_alerts(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    denied = await client.post("/api/v1/alerts/webhook", json=PAYLOAD)
    assert denied.status_code == 401
    token = settings.alert_webhook_token.get_secret_value()
    accepted = await client.post(
        "/api/v1/alerts/webhook", json=PAYLOAD, headers={"Authorization": f"Bearer {token}"}
    )
    assert accepted.status_code == 204
    headers = await register(client)
    alerts = (await client.get("/api/v1/alerts", headers=headers)).json()
    assert alerts[0]["name"] == "AgentRunFailureRateHigh"
    assert alerts[0]["severity"] == "critical"


async def test_sync_is_due_when_catalog_is_empty_then_waits(
    settings: Settings, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    assert await _seconds_until_due(settings, session_factory) == 0
    await seed_catalog(session_factory)
    from app.db.models import SyncStatus, utcnow
    from app.db.repository import SyncRunRepository

    async with session_factory() as session, session.begin():
        run = await SyncRunRepository(session).start("3")
        run.status = SyncStatus.SUCCESS.value
        run.finished_at = utcnow()
    delay = await _seconds_until_due(settings, session_factory)
    assert settings.sync_interval_minutes * 60 - 5 < delay <= settings.sync_interval_minutes * 60
