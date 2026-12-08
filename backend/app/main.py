"""FastAPI application factory."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from prometheus_client import make_asgi_app
from redis.asyncio import Redis

from app.api.router import api_router
from app.config import Settings, get_settings
from app.core.logging import configure_logging
from app.core.telemetry import setup_telemetry
from app.db.session import create_engine, create_session_factory
from app.exceptions import AppError
from app.llm.router import build_router
from app.memory.long_term import LongTermMemory

logger = logging.getLogger(__name__)

DESCRIPTION = """
Мультиагентный консультант по новостройкам DOGMA.

1. `POST /api/v1/auth/register` → токен, кнопка **Authorize**.
2. `POST /api/v1/sessions` → диалог.
3. `POST /api/v1/sessions/{id}/runs` → запуск графа агентов (Run).
4. `GET /api/v1/runs/{id}` или SSE `GET /api/v1/runs/{id}/events` → траектория и результат.

Структурированный поиск без LLM: `POST /api/v1/apartments/search`.
"""


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level, service=settings.service_name)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = create_engine(settings)
        shutdown_telemetry = setup_telemetry(
            settings, f"{settings.service_name}-api", engine=engine
        )
        redis = Redis.from_url(settings.redis_url, decode_responses=True)
        app.state.settings = settings
        app.state.engine = engine
        app.state.session_factory = create_session_factory(engine)
        app.state.redis = redis
        router, closables = build_router(settings)
        app.state.long_term = LongTermMemory(
            app.state.session_factory,
            router,
            min_confidence=settings.memory_min_confidence,
            top_k=settings.memory_top_k,
        )
        logger.info("application started", extra={"env": settings.app_env})
        try:
            yield
        finally:
            for closable in closables:
                await closable.aclose()
            await redis.aclose()
            await engine.dispose()
            shutdown_telemetry()
            logger.info("application stopped")

    app = FastAPI(
        title="DOGMA Agents",
        version="1.0.0",
        description=DESCRIPTION,
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.cors_origins),
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(api_router)
    app.mount("/metrics", make_asgi_app())
    _register_error_handlers(app)
    if settings.otel_enabled:
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

        FastAPIInstrumentor.instrument_app(app, excluded_urls="health,ready,metrics")
    return app


def _error(status_code: int, code: str, message: str, details: Any = None) -> JSONResponse:
    body: dict[str, Any] = {"error": {"code": code, "message": message}}
    if details is not None:
        body["error"]["details"] = details
    return JSONResponse(status_code=status_code, content=body)


def _register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def app_error_handler(_: Request, exc: AppError) -> JSONResponse:
        log = logger.warning if exc.status_code < 500 else logger.error
        log("request failed", extra={"code": exc.code, "status_code": exc.status_code})
        return _error(exc.status_code, exc.code, exc.message, exc.details)

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
        details = [
            {
                "field": ".".join(str(part) for part in error["loc"] if part != "body"),
                "message": error["msg"],
            }
            for error in exc.errors()
        ]
        return _error(422, "validation_error", "Некорректные параметры запроса", details)

    @app.exception_handler(HTTPException)
    async def http_error_handler(_: Request, exc: HTTPException) -> JSONResponse:
        return _error(exc.status_code, "http_error", str(exc.detail))

    @app.exception_handler(Exception)
    async def unexpected_error_handler(_: Request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled error", exc_info=exc)
        return _error(500, "internal_error", "Внутренняя ошибка сервиса")
