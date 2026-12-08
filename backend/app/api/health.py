"""Liveness and readiness probes."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import text

from app.api.deps import RedisDep, SearchServiceDep, SessionDep

logger = logging.getLogger(__name__)
router = APIRouter(tags=["health"])


class HealthResponse(BaseModel):
    status: str


class ReadyResponse(BaseModel):
    status: str
    database: str
    redis: str
    available_apartments: int


@router.get("/health", response_model=HealthResponse, summary="Процесс жив")
async def health() -> HealthResponse:
    return HealthResponse(status="ok")


@router.get(
    "/ready",
    response_model=ReadyResponse,
    summary="Готовность: Postgres и Redis доступны",
    responses={503: {"description": "Зависимость недоступна"}},
)
async def ready(
    session: SessionDep, redis: RedisDep, search: SearchServiceDep
) -> ReadyResponse | JSONResponse:
    try:
        await session.execute(text("SELECT 1"))
        await redis.ping()
        freshness = await search.freshness()
    except Exception:
        logger.exception("readiness check failed")
        body: dict[str, Any] = {
            "error": {"code": "not_ready", "message": "Postgres или Redis недоступны"}
        }
        return JSONResponse(status_code=503, content=body)
    return ReadyResponse(
        status="ready",
        database="ok",
        redis="ok",
        available_apartments=freshness.available_apartments,
    )
