import argparse
import json
from typing import Any

import pytest
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine

from app import cli
from app.config import Settings
from app.parser.client import DogmaApiClient
from app.services import catalog_sync
from app.services.catalog_sync import CATALOG_VERSION_KEY
from tests.factories import FakeSource, raw_object


@pytest.fixture
def cli_settings(settings: Settings, engine: AsyncEngine) -> Settings:
    # `engine` is requested so tables are truncated after the test.
    return settings.model_copy(update={"parser_city_ids": (3,)})


@pytest.fixture
def fake_source(monkeypatch: pytest.MonkeyPatch) -> FakeSource:
    source = FakeSource([raw_object(i) for i in range(1, 6)])

    class PatchedClient(DogmaApiClient):
        def __init__(self, settings: Settings, **kwargs: Any) -> None:
            async def no_sleep(_: float) -> None:
                return None

            super().__init__(settings, http_client=source.client(settings), sleep=no_sleep)

    monkeypatch.setattr(cli, "DogmaApiClient", PatchedClient)
    monkeypatch.setattr(catalog_sync, "DogmaApiClient", PatchedClient)
    return source


def _args(argv: list[str]) -> argparse.Namespace:
    return cli.build_parser().parse_args(argv)


async def test_sync_then_stats(
    cli_settings: Settings,
    fake_source: FakeSource,
    redis: Redis,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert await cli.run_sync(_args(["sync"]), cli_settings) == 0
    output = capsys.readouterr().out
    assert "success" in output
    assert "Краснодар" in output
    assert await redis.get(CATALOG_VERSION_KEY) == "1"

    assert await cli.run_sync(_args(["sync"]), cli_settings) == 0  # idempotent re-run
    second = capsys.readouterr().out
    total_line = next(line for line in second.splitlines() if line.startswith("TOTAL"))
    assert total_line.split()[1:] == ["5", "0", "0", "5", "0"]  # fetched new updated same removed
    assert await redis.get(CATALOG_VERSION_KEY) == "2"

    assert await cli.run_stats(cli_settings) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["apartments_by_status"] == {"available": 5}
    assert payload["last_sync"]["status"] == "success"
    assert payload["complexes"][0]["available"] == 5


async def test_demo_limit_returns_partial_exit_code(
    cli_settings: Settings, fake_source: FakeSource, redis: Redis
) -> None:
    args = _args(["sync", "--max-lots", "2", "--page-size", "2"])
    assert await cli.run_sync(args, cli_settings) == 2


async def test_sync_by_city_name(
    cli_settings: Settings, fake_source: FakeSource, redis: Redis
) -> None:
    assert await cli.run_sync(_args(["sync", "--city", "краснодар"]), cli_settings) == 0
    with pytest.raises(SystemExit, match="Unknown city"):
        await cli.run_sync(_args(["sync", "--city", "Москва"]), cli_settings)


async def test_failed_sync_keeps_catalog_version(
    cli_settings: Settings, fake_source: FakeSource, redis: Redis
) -> None:
    fake_source.broken_offsets = {0}
    assert await cli.run_sync(_args(["sync"]), cli_settings) == 1
    assert await redis.get(CATALOG_VERSION_KEY) is None


async def test_concurrent_sync_is_rejected(
    cli_settings: Settings, fake_source: FakeSource, redis: Redis, engine: AsyncEngine
) -> None:
    from sqlalchemy import func, select

    async with engine.connect() as connection:
        await connection.scalar(select(func.pg_advisory_lock(catalog_sync.SYNC_LOCK_KEY)))
        try:
            assert await cli.run_sync(_args(["sync"]), cli_settings) == 3
        finally:
            await connection.scalar(select(func.pg_advisory_unlock(catalog_sync.SYNC_LOCK_KEY)))
