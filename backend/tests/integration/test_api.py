from collections.abc import AsyncIterator
from datetime import UTC, datetime

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config import Settings
from app.db.repository import ApartmentRepository
from app.main import create_app
from tests.factories import CATALOG, catalog_apartments

T0 = datetime(2026, 11, 1, tzinfo=UTC)
KNOWN_URLS = {f"https://dogma.ru/flat/{row[0]}" for row in CATALOG}


async def make_client(settings: Settings, *, seed: bool = True) -> AsyncIterator[httpx.AsyncClient]:
    app: FastAPI = create_app(settings)
    async with app.router.lifespan_context(app):
        if seed:
            async with app.state.session_factory() as session:
                await ApartmentRepository(session).upsert_many(catalog_apartments(), seen_at=T0)
                await session.commit()
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client


@pytest.fixture
async def client(settings: Settings, engine: AsyncEngine) -> AsyncIterator[httpx.AsyncClient]:
    async for c in make_client(settings):
        yield c


async def register(client: httpx.AsyncClient, email: str = "anna@example.com") -> dict[str, str]:
    response = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "secret123", "display_name": "Анна"},
    )
    assert response.status_code == 201, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def test_health(client: httpx.AsyncClient) -> None:
    response = await client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_ready(client: httpx.AsyncClient) -> None:
    response = await client.get("/ready")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "database": "ok",
        "redis": "ok",
        "available_apartments": len(CATALOG),
    }


async def test_register_login_me(client: httpx.AsyncClient) -> None:
    headers = await register(client, "Anna@Example.com")
    me = await client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["email"] == "anna@example.com"

    login = await client.post(
        "/api/v1/auth/login", json={"email": "ANNA@example.com", "password": "secret123"}
    )
    assert login.status_code == 200
    assert login.json()["token_type"] == "bearer"


async def test_duplicate_email_conflict(client: httpx.AsyncClient) -> None:
    await register(client)
    response = await client.post(
        "/api/v1/auth/register",
        json={"email": "anna@example.com", "password": "other123", "display_name": "Другая"},
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "email_taken"


async def test_wrong_password_and_weak_password(client: httpx.AsyncClient) -> None:
    await register(client)
    wrong = await client.post(
        "/api/v1/auth/login", json={"email": "anna@example.com", "password": "nope1234"}
    )
    assert wrong.status_code == 401
    weak = await client.post(
        "/api/v1/auth/register",
        json={"email": "b@example.com", "password": "onlyletters", "display_name": "Б"},
    )
    assert weak.status_code == 422


@pytest.mark.parametrize("header", [None, "Bearer garbage", "Basic abc"])
async def test_protected_endpoints_require_token(
    client: httpx.AsyncClient, header: str | None
) -> None:
    headers = {"Authorization": header} if header else {}
    response = await client.get("/api/v1/sessions", headers=headers)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


async def test_sessions_are_private(client: httpx.AsyncClient) -> None:
    anna = await register(client)
    boris = await register(client, "boris@example.com")
    created = await client.post("/api/v1/sessions", json={}, headers=anna)
    assert created.status_code == 201
    session_id = created.json()["id"]
    assert created.json()["title"] == "Новый диалог"

    own = await client.get(f"/api/v1/sessions/{session_id}/messages", headers=anna)
    assert own.status_code == 200
    assert own.json() == []
    foreign = await client.get(f"/api/v1/sessions/{session_id}/messages", headers=boris)
    assert foreign.status_code == 404
    listed = await client.get("/api/v1/sessions", headers=boris)
    assert listed.json() == []


async def test_structured_search_task_example(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/api/v1/apartments/search",
        json={"max_price": 7000000, "min_area": 30, "complex_name": "Самолёт", "rooms": 0},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["total_found"] == 3
    assert body["filters"]["complex_name"] == "МКР Самолёт"
    first = body["items"][0]
    for field in ("complex_name", "price", "area", "rooms", "floor", "status", "url"):
        assert field in first
    assert first["area"] == 31.5  # number, not a string
    assert first["url"] in KNOWN_URLS
    assert "550 000" in body["items"][1]["explanation"]
    assert body["data_freshness"]["available_apartments"] == len(CATALOG)


async def test_structured_search_validation_error_format(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/api/v1/apartments/search", json={"min_price": 9000000, "max_price": 1, "limit": 500}
    )
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "validation_error"
    fields = {d["field"] for d in error["details"]}
    assert "limit" in fields


async def test_structured_search_ambiguous_complex(client: httpx.AsyncClient) -> None:
    response = await client.post("/api/v1/apartments/search", json={"complex_name": "Парк"})
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "filter_value_not_resolved"
    assert error["details"]["reason"] == "ambiguous"
    assert error["details"]["candidates"] == ["DОГМА ПАРК", "Парк Победы", "Парк Победы 3"]


async def test_structured_search_unknown_complex(client: httpx.AsyncClient) -> None:
    response = await client.post("/api/v1/apartments/search", json={"complex_name": "Луна"})
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["details"]["reason"] == "not_found"
    assert error["message"].startswith("ЖК «Луна» в базе нет.")


async def test_complexes(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/v1/complexes")
    assert response.status_code == 200
    names = [item["name"] for item in response.json()["items"]]
    assert names == sorted(names)
    assert "Рекорд 2" in names


async def test_empty_database_message(settings: Settings, engine: AsyncEngine) -> None:
    async for client in make_client(settings, seed=False):
        response = await client.post("/api/v1/apartments/search", json={"max_price": 7_000_000})
        assert response.status_code == 200
        assert "База квартир пока пуста" in response.json()["message"]


async def test_openapi_documents_endpoints(client: httpx.AsyncClient) -> None:
    paths = (await client.get("/openapi.json")).json()["paths"]
    for path in ("/api/v1/auth/register", "/api/v1/sessions", "/api/v1/apartments/search"):
        assert path in paths
