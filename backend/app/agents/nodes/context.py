"""load_context: L1 session turns, L2 memory, catalog freshness and vocabulary."""

from __future__ import annotations

import uuid
from typing import Any

from app.agents.deps import AgentDeps
from app.agents.state import AgentState
from app.db.repository import ApartmentRepository, SyncRunRepository
from app.services.search import SearchService


async def load_context(state: AgentState, deps: AgentDeps) -> dict[str, Any]:
    session_id = uuid.UUID(state["session_id"])
    run_id = uuid.UUID(state["run_id"])
    session_context = await deps.short_term.load(session_id, exclude_run=run_id)
    memory = await deps.long_term.retrieve(uuid.UUID(state["user_id"]), state["message"])
    async with deps.session_factory() as session:
        search = SearchService(
            ApartmentRepository(session),
            SyncRunRepository(session),
            default_limit=deps.settings.default_search_limit,
            max_limit=deps.settings.max_search_limit,
        )
        freshness = await search.freshness()
        complexes = await search.complex_names()
        cities = await search.city_names()
    return {
        "history": session_context.render(),
        "memory": memory.render(),
        "profile": {fact.key: fact.value for fact in memory.facts},
        "freshness": freshness.model_dump(mode="json"),
        "complexes": complexes,
        "cities": cities,
        "facts": [],
        "analysis": [],
        "revisions": 0,
        "feedback": [],
    }
