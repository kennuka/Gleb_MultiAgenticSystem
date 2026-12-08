import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import httpx
import pytest
import respx
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.db.repository import ApartmentRepository
from app.services.catalog_sync import CATALOG_VERSION_KEY
from app.tools import default_registry
from app.tools.base import ToolContext, ToolRegistry

T0 = datetime(2026, 11, 1, tzinfo=UTC)


@pytest.fixture
async def ctx(
    settings: Settings, session_factory: async_sessionmaker[AsyncSession], redis: Redis
) -> AsyncIterator[ToolContext]:
    from tests.factories import catalog_apartments

    async with session_factory() as session:
        await ApartmentRepository(session).upsert_many(catalog_apartments(), seen_at=T0)
        await session.commit()
    yield ToolContext(settings=settings, session_factory=session_factory, redis=redis)


@pytest.fixture
def registry() -> ToolRegistry:
    return default_registry()


def fact_map(result: object) -> dict[str, object]:
    return {f.key: (f.number if f.number is not None else f.text) for f in result.facts}  # type: ignore[attr-defined]


async def test_search_returns_items_and_facts(registry: ToolRegistry, ctx: ToolContext) -> None:
    result = await registry.execute(
        "search_apartments",
        json.dumps({"complex_name": "Самолёт", "rooms": 0, "max_price": 7_000_000, "min_area": 30}),
        ctx,
    )
    assert result.ok
    assert result.data["total_found"] == 3
    facts = fact_map(result)
    assert facts["search.total_found"] == 3
    first = result.data["items"][0]
    assert facts[f"apartment:{first['id']}.price"] == first["price_rub"]
    assert facts[f"apartment:{first['id']}.complex"] == "МКР Самолёт"


async def test_search_ambiguous_complex_asks_for_clarification(
    registry: ToolRegistry, ctx: ToolContext
) -> None:
    result = await registry.execute("search_apartments", {"complex_name": "Парк"}, ctx)
    assert result.ok is False
    assert result.data["candidates"]
    assert "Уточните" in result.data["clarification"]


async def test_invalid_arguments_are_reported(registry: ToolRegistry, ctx: ToolContext) -> None:
    bad_json = await registry.execute("search_apartments", "{not json", ctx)
    assert bad_json.ok is False
    bad_value = await registry.execute("mortgage_calc", {"rate_percent": 5}, ctx)
    assert bad_value.ok is False
    assert "apartment_id или price" in bad_value.content
    unknown = await registry.execute("rm_rf", {}, ctx)
    assert unknown.ok is False


async def test_cache_is_invalidated_by_catalog_version(
    registry: ToolRegistry, ctx: ToolContext, redis: Redis
) -> None:
    args = {"rooms": 0}
    first = await registry.execute("market_stats", args, ctx)
    keys = await redis.keys("tool:market_stats:v0:*")
    assert len(keys) == 1
    await registry.execute("market_stats", args, ctx)  # hit
    await redis.incr(CATALOG_VERSION_KEY)
    third = await registry.execute("market_stats", args, ctx)
    assert await redis.keys("tool:market_stats:v1:*")
    assert first.data == third.data


async def test_market_stats(registry: ToolRegistry, ctx: ToolContext) -> None:
    result = await registry.execute("market_stats", {"complex_name": "самолет", "rooms": 0}, ctx)
    assert result.ok
    assert result.data["scope"] == "МКР Самолёт, студия"
    assert result.data["count"] == 5
    assert result.data["min_price_rub"] == 5_365_500
    assert result.data["median_price_rub"] == 6_450_000
    assert any(f.key.endswith(".median_price") for f in result.facts)


async def test_list_complexes_by_city(registry: ToolRegistry, ctx: ToolContext) -> None:
    result = await registry.execute("list_complexes", {"city": "краснодар"}, ctx)
    assert result.ok
    names = {c["complex"] for c in result.data["complexes"]}
    assert "Рекорд 2" in names


async def test_compare(registry: ToolRegistry, ctx: ToolContext) -> None:
    result = await registry.execute("compare_apartments", {"apartment_ids": [1, 6, 9]}, ctx)
    assert result.ok
    assert result.data["cheapest_id"] == 1
    assert result.data["largest_id"] == 6
    assert result.data["price_spread_rub"] == 11_721_675 - 5_365_500
    missing = await registry.execute("compare_apartments", {"apartment_ids": [1, 999]}, ctx)
    assert missing.ok is False


async def test_mortgage_for_apartment_with_defaults(
    registry: ToolRegistry, ctx: ToolContext
) -> None:
    result = await registry.execute("mortgage_calc", {"apartment_id": 2, "years": 15}, ctx)
    assert result.ok
    data = result.data
    assert data["price_rub"] == 6_450_000
    assert data["down_payment_rub"] == 1_290_000  # 20% default
    assert data["years"] == 15
    assert "ставка 18%" in data["defaults_used"]
    facts = fact_map(result)
    assert facts["mortgage:2.monthly_payment"] == data["monthly_payment_rub"]


@respx.mock
async def test_run_python_via_sandbox(registry: ToolRegistry, ctx: ToolContext) -> None:
    route = respx.post(f"{ctx.settings.sandbox_url}/execute").mock(
        return_value=httpx.Response(
            200, json={"ok": True, "result": {"avg": 6.5, "items": [1, 2]}, "stdout": ""}
        )
    )
    result = await registry.execute("run_python", {"code": "result = 1", "data": [1]}, ctx)
    assert result.ok
    assert json.loads(route.calls.last.request.content)["data"] == [1]
    keys = {f.key for f in result.facts}
    assert {"python:1.avg", "python:1.items[0]", "python:1.items[1]"} <= keys


@respx.mock
@pytest.mark.parametrize(
    ("response", "fragment"),
    [
        (
            httpx.Response(200, json={"ok": False, "rejected": True, "error": "код отклонён"}),
            "отклонён",
        ),
        (
            httpx.Response(200, json={"ok": False, "error": "ZeroDivisionError"}),
            "Ошибка выполнения",
        ),
        (httpx.Response(502), "недоступна"),
    ],
)
async def test_run_python_failures(
    registry: ToolRegistry, ctx: ToolContext, response: httpx.Response, fragment: str
) -> None:
    respx.post(f"{ctx.settings.sandbox_url}/execute").mock(return_value=response)
    result = await registry.execute("run_python", {"code": "result = 1"}, ctx)
    assert result.ok is False
    assert fragment in result.content
