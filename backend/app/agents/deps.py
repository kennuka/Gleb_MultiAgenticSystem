"""Dependencies shared by all agent nodes (built once per worker process)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.llm.router import LLMRouter
from app.memory.long_term import LongTermMemory
from app.memory.procedural import Workspace
from app.memory.short_term import ShortTermMemory
from app.tools.base import ToolContext, ToolRegistry


@dataclass(slots=True)
class AgentDeps:
    settings: Settings
    router: LLMRouter
    registry: ToolRegistry
    workspace: Workspace
    short_term: ShortTermMemory
    long_term: LongTermMemory
    session_factory: async_sessionmaker[AsyncSession]
    redis: Redis

    def tool_context(self, user_id: str | None) -> ToolContext:
        return ToolContext(
            settings=self.settings,
            session_factory=self.session_factory,
            redis=self.redis,
            user_id=uuid.UUID(user_id) if user_id else None,
        )

    @classmethod
    def build(
        cls,
        settings: Settings,
        router: LLMRouter,
        registry: ToolRegistry,
        session_factory: async_sessionmaker[AsyncSession],
        redis: Redis,
    ) -> AgentDeps:
        return cls(
            settings=settings,
            router=router,
            registry=registry,
            workspace=Workspace(settings.workspace_dir),
            short_term=ShortTermMemory(
                redis,
                session_factory,
                window=settings.short_term_window,
                ttl_seconds=settings.short_term_ttl_seconds,
            ),
            long_term=LongTermMemory(
                session_factory,
                router,
                min_confidence=settings.memory_min_confidence,
                top_k=settings.memory_top_k,
            ),
            session_factory=session_factory,
            redis=redis,
        )
