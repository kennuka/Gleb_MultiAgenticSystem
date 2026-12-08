"""Shared builders for orchestration tests."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Run
from app.db.repository import ApartmentRepository
from app.db.users import ChatRepository, UserRepository
from app.orchestration import queue
from tests.factories import catalog_apartments

T0 = datetime(2026, 11, 1, tzinfo=UTC)


async def seed_catalog(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with session_factory() as session, session.begin():
        await ApartmentRepository(session).upsert_many(catalog_apartments(), seen_at=T0)


async def make_user_and_chat(
    session_factory: async_sessionmaker[AsyncSession],
) -> tuple[uuid.UUID, uuid.UUID]:
    async with session_factory() as session, session.begin():
        user = await UserRepository(session).create(
            email=f"{uuid.uuid4().hex[:10]}@example.com", password_hash="x", display_name="Тест"
        )
        chat = await ChatRepository(session).create_session(user.id, "Новый диалог")
        return user.id, chat.id


async def submit(
    session_factory: async_sessionmaker[AsyncSession],
    user_id: uuid.UUID,
    chat_id: uuid.UUID,
    message: str,
) -> uuid.UUID:
    async with session_factory() as session, session.begin():
        run = await queue.enqueue(
            session, user_id=user_id, session_id=chat_id, message=message, max_attempts=3
        )
        return run.id


async def claim(session_factory: async_sessionmaker[AsyncSession], owner: str = "w1") -> Run:
    run = await queue.claim(session_factory, owner=owner, lease_seconds=60)
    assert run is not None
    return run
