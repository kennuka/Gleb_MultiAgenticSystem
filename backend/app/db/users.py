"""Users and chat sessions repositories."""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ChatSession, Message, User, utcnow


class EmailTakenError(Exception):
    pass


class UserRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, *, email: str, password_hash: str, display_name: str) -> User:
        user = User(email=email, password_hash=password_hash, display_name=display_name)
        self._session.add(user)
        try:
            async with self._session.begin_nested():
                await self._session.flush()
        except IntegrityError as exc:
            raise EmailTakenError(email) from exc
        return user

    async def get(self, user_id: uuid.UUID) -> User | None:
        return await self._session.get(User, user_id)

    async def get_by_email(self, email: str) -> User | None:
        return await self._session.scalar(select(User).where(User.email == email))


class ChatRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create_session(self, user_id: uuid.UUID, title: str) -> ChatSession:
        chat = ChatSession(user_id=user_id, title=title)
        self._session.add(chat)
        await self._session.flush()
        return chat

    async def get_session(self, session_id: uuid.UUID, user_id: uuid.UUID) -> ChatSession | None:
        return await self._session.scalar(
            select(ChatSession).where(ChatSession.id == session_id, ChatSession.user_id == user_id)
        )

    async def list_sessions(self, user_id: uuid.UUID, limit: int = 50) -> Sequence[ChatSession]:
        result = await self._session.scalars(
            select(ChatSession)
            .where(ChatSession.user_id == user_id)
            .order_by(ChatSession.updated_at.desc())
            .limit(limit)
        )
        return result.all()

    async def add_message(
        self,
        session_id: uuid.UUID,
        role: str,
        content: str,
        *,
        run_id: uuid.UUID | None = None,
        payload: dict[str, object] | None = None,
    ) -> Message:
        message = Message(
            session_id=session_id, role=role, content=content, run_id=run_id, payload=payload
        )
        self._session.add(message)
        chat = await self._session.get(ChatSession, session_id)
        if chat is not None:
            chat.updated_at = utcnow()
        await self._session.flush()
        return message

    async def list_messages(
        self, session_id: uuid.UUID, *, after_id: int | None = None, limit: int = 200
    ) -> Sequence[Message]:
        statement = select(Message).where(Message.session_id == session_id)
        if after_id is not None:
            statement = statement.where(Message.id > after_id)
        result = await self._session.scalars(statement.order_by(Message.id).limit(limit))
        return result.all()

    async def last_messages(self, session_id: uuid.UUID, limit: int) -> list[Message]:
        result = await self._session.scalars(
            select(Message)
            .where(Message.session_id == session_id)
            .order_by(Message.id.desc())
            .limit(limit)
        )
        return list(reversed(result.all()))
