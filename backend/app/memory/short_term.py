"""L1 short-term memory: the recent turns of a chat session.

Postgres (`messages`, `chat_sessions.summary`) is the source of truth; Redis keeps the
last `window` turns of active sessions as a TTL cache so the planner does not query the
database on every run. Turns older than the window are folded into a rolling summary.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass

from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import ChatSession, Message

_MAX_TURN_CHARS = 1500


@dataclass(frozen=True, slots=True)
class Turn:
    role: str
    content: str


@dataclass(frozen=True, slots=True)
class SessionContext:
    summary: str | None
    turns: list[Turn]

    def render(self) -> str:
        parts: list[str] = []
        if self.summary:
            parts.append(f"Краткое содержание ранее: {self.summary}")
        for turn in self.turns:
            who = "Пользователь" if turn.role == "user" else "Ассистент"
            parts.append(f"{who}: {turn.content}")
        return "\n".join(parts)


def _key(session_id: uuid.UUID) -> str:
    return f"stm:{session_id}"


def _summary_key(session_id: uuid.UUID) -> str:
    return f"stm:{session_id}:summary"


class ShortTermMemory:
    def __init__(
        self,
        redis: Redis,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        window: int,
        ttl_seconds: int,
    ) -> None:
        self._redis = redis
        self._session_factory = session_factory
        self._window = window
        self._ttl = ttl_seconds

    async def load(
        self, session_id: uuid.UUID, *, exclude_run: uuid.UUID | None = None
    ) -> SessionContext:
        """Recent turns, oldest first. `exclude_run` drops the current run's own user message."""
        cached = await self._redis.lrange(_key(session_id), 0, -1)
        if cached:
            summary = await self._redis.get(_summary_key(session_id))
            turns = [Turn(**json.loads(item)) for item in cached]
            return SessionContext(summary=str(summary) if summary else None, turns=turns)
        return await self._rebuild(session_id, exclude_run)

    async def _rebuild(
        self, session_id: uuid.UUID, exclude_run: uuid.UUID | None
    ) -> SessionContext:
        async with self._session_factory() as session:
            chat = await session.get(ChatSession, session_id)
            statement = select(Message).where(Message.session_id == session_id)
            if exclude_run is not None:
                statement = statement.where(
                    (Message.run_id.is_(None)) | (Message.run_id != exclude_run)
                )
            rows = (
                await session.scalars(statement.order_by(Message.id.desc()).limit(self._window))
            ).all()
        turns = [Turn(role=m.role, content=m.content[:_MAX_TURN_CHARS]) for m in reversed(rows)]
        summary = chat.summary if chat else None
        if turns:
            async with self._redis.pipeline(transaction=True) as pipe:
                pipe.delete(_key(session_id))
                pipe.rpush(
                    _key(session_id),
                    *[
                        json.dumps({"role": t.role, "content": t.content}, ensure_ascii=False)
                        for t in turns
                    ],
                )
                pipe.expire(_key(session_id), self._ttl)
                if summary:
                    pipe.set(_summary_key(session_id), summary, ex=self._ttl)
                await pipe.execute()
        return SessionContext(summary=summary, turns=turns)

    async def append(self, session_id: uuid.UUID, turns: list[Turn]) -> None:
        """Add finished turns to the cache if it is warm (a cold cache rebuilds from Postgres)."""
        key = _key(session_id)
        if not turns or not await self._redis.exists(key):
            return
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.rpush(
                key,
                *[
                    json.dumps(
                        {"role": t.role, "content": t.content[:_MAX_TURN_CHARS]},
                        ensure_ascii=False,
                    )
                    for t in turns
                ],
            )
            pipe.ltrim(key, -self._window, -1)
            pipe.expire(key, self._ttl)
            await pipe.execute()

    async def set_summary(self, session_id: uuid.UUID, summary: str, until_message_id: int) -> None:
        async with self._session_factory() as session, session.begin():
            chat = await session.get(ChatSession, session_id)
            if chat is not None:
                chat.summary = summary
                chat.summarized_until_id = until_message_id
        await self._redis.set(_summary_key(session_id), summary, ex=self._ttl)

    async def turns_to_fold(self, session_id: uuid.UUID) -> tuple[str | None, list[Message]]:
        """Messages that fell out of the window and are not yet in the summary."""
        async with self._session_factory() as session:
            chat = await session.get(ChatSession, session_id)
            if chat is None:
                return None, []
            newest = (
                await session.scalars(
                    select(Message.id)
                    .where(Message.session_id == session_id)
                    .order_by(Message.id.desc())
                    .limit(self._window)
                )
            ).all()
            if len(newest) < self._window:
                return chat.summary, []
            boundary = min(newest)
            statement = select(Message).where(
                Message.session_id == session_id, Message.id < boundary
            )
            if chat.summarized_until_id is not None:
                statement = statement.where(Message.id > chat.summarized_until_id)
            rows = (await session.scalars(statement.order_by(Message.id))).all()
            return chat.summary, list(rows)
