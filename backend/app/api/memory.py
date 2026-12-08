"""Long-term memory: see and forget what the agents remember about you."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Request, status

from app.api.deps import CurrentUser
from app.exceptions import NotFoundError
from app.memory.long_term import LongTermMemory
from app.schemas.runs import FactOut

router = APIRouter(prefix="/memory", tags=["memory"])


def _memory(request: Request) -> LongTermMemory:
    memory: LongTermMemory = request.app.state.long_term
    return memory


@router.get("/facts", response_model=list[FactOut], summary="Факты обо мне (L2)")
async def list_facts(
    request: Request, user: CurrentUser, include_history: bool = False
) -> list[FactOut]:
    facts = await _memory(request).list_facts(user.id, include_history=include_history)
    return [FactOut(**{k: getattr(f, k) for k in FactOut.model_fields}) for f in facts]


@router.delete(
    "/facts/{fact_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Забыть факт (вместе с историей этого ключа)",
)
async def delete_fact(fact_id: uuid.UUID, request: Request, user: CurrentUser) -> None:
    if not await _memory(request).delete_fact(user.id, fact_id):
        raise NotFoundError("Факт")
