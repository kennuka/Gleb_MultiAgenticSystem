"""Chat sessions."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, status

from app.api.deps import CurrentUser, SessionDep
from app.db.users import ChatRepository
from app.exceptions import NotFoundError
from app.schemas.sessions import MessageOut, SessionCreate, SessionOut

router = APIRouter(prefix="/sessions", tags=["sessions"])

DEFAULT_TITLE = "Новый диалог"


@router.post("", response_model=SessionOut, status_code=status.HTTP_201_CREATED)
async def create_session(body: SessionCreate, user: CurrentUser, session: SessionDep) -> SessionOut:
    chat = await ChatRepository(session).create_session(user.id, body.title or DEFAULT_TITLE)
    return SessionOut.model_validate(chat)


@router.get("", response_model=list[SessionOut])
async def list_sessions(user: CurrentUser, session: SessionDep) -> list[SessionOut]:
    chats = await ChatRepository(session).list_sessions(user.id)
    return [SessionOut.model_validate(chat) for chat in chats]


@router.get("/{session_id}/messages", response_model=list[MessageOut])
async def list_messages(
    session_id: uuid.UUID, user: CurrentUser, session: SessionDep
) -> list[MessageOut]:
    repository = ChatRepository(session)
    if await repository.get_session(session_id, user.id) is None:
        raise NotFoundError("Диалог")
    return [MessageOut.model_validate(m) for m in await repository.list_messages(session_id)]
