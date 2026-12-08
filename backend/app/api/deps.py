"""FastAPI dependencies: settings, DB session, current user, services."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.core.security import InvalidTokenError, decode_access_token
from app.db.models import User
from app.db.repository import ApartmentRepository, SyncRunRepository
from app.db.users import UserRepository
from app.exceptions import UnauthorizedError
from app.services.search import SearchService

_bearer = HTTPBearer(auto_error=False)


def get_settings_dep(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    """One session per request; committed on success, rolled back on error."""
    async with request.app.state.session_factory() as session, session.begin():
        yield session


def get_redis(request: Request) -> Redis:
    redis: Redis = request.app.state.redis
    return redis


SettingsDep = Annotated[Settings, Depends(get_settings_dep)]
SessionDep = Annotated[AsyncSession, Depends(get_session)]
RedisDep = Annotated[Redis, Depends(get_redis)]


async def get_current_user(
    session: SessionDep,
    settings: SettingsDep,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> User:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise UnauthorizedError()
    try:
        user_id = decode_access_token(credentials.credentials, settings)
    except InvalidTokenError as exc:
        raise UnauthorizedError("Токен недействителен или истёк") from exc
    user = await UserRepository(session).get(user_id)
    if user is None:
        raise UnauthorizedError("Пользователь не найден")
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


def get_search_service(session: SessionDep, settings: SettingsDep) -> SearchService:
    return SearchService(
        ApartmentRepository(session),
        SyncRunRepository(session),
        default_limit=settings.default_search_limit,
        max_limit=settings.max_search_limit,
    )


SearchServiceDep = Annotated[SearchService, Depends(get_search_service)]
