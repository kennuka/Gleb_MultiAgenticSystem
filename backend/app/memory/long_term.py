"""L2 long-term memory: bi-temporal user facts and episodic summaries (pgvector).

Facts are keyed (`budget_max`, `preferred_city`, ...). A new value for an existing key
does not overwrite the old row: the old row is closed (`invalid_at`, `superseded_by`) and
a new one becomes the single active fact for that key. History stays queryable, and
retrieval only ever sees current knowledge — the main weakness of plain vector RAG,
which would return both "budget 7M" and "budget 10M".
"""

from __future__ import annotations

import logging
import math
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core import metrics
from app.db.models import MemoryEpisode, MemoryFact, utcnow
from app.exceptions import AppError
from app.llm.router import LLMRouter

logger = logging.getLogger(__name__)

FactKey = Literal[
    "budget_max",
    "budget_min",
    "rooms",
    "preferred_city",
    "preferred_complex",
    "min_area",
    "down_payment",
    "mortgage_rate",
    "mortgage_years",
    "family",
    "floor_preference",
    "other",
]
FACT_KEYS: tuple[str, ...] = FactKey.__args__  # type: ignore[attr-defined]
EPISODE_HALF_LIFE_DAYS = 60


class ExtractedFact(BaseModel):
    key: FactKey
    value: str = Field(min_length=1, max_length=200)
    statement: str = Field(min_length=3, max_length=300, description="Факт одной фразой")
    confidence: float = Field(ge=0, le=1)


@dataclass(frozen=True, slots=True)
class FactView:
    id: uuid.UUID
    key: str
    value: str
    statement: str
    confidence: float
    valid_from: datetime
    invalid_at: datetime | None


@dataclass(frozen=True, slots=True)
class EpisodeView:
    id: uuid.UUID
    summary: str
    created_at: datetime
    score: float


@dataclass(frozen=True, slots=True)
class MemoryContext:
    facts: list[FactView]
    episodes: list[EpisodeView]

    def render(self) -> str:
        lines: list[str] = []
        if self.facts:
            lines.append("Известно о пользователе (актуальные факты):")
            lines.extend(f"- {f.statement}" for f in self.facts)
        if self.episodes:
            lines.append("Похожие прошлые обращения:")
            lines.extend(f"- {e.created_at:%d.%m.%Y}: {e.summary}" for e in self.episodes)
        return "\n".join(lines)


@dataclass(slots=True)
class FactWriteResult:
    created: int = 0
    superseded: int = 0
    unchanged: int = 0
    skipped: int = 0


def _view(fact: MemoryFact) -> FactView:
    return FactView(
        id=fact.id,
        key=fact.key,
        value=fact.value,
        statement=fact.statement,
        confidence=fact.confidence,
        valid_from=fact.valid_from,
        invalid_at=fact.invalid_at,
    )


class LongTermMemory:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        router: LLMRouter,
        *,
        min_confidence: float,
        top_k: int,
    ) -> None:
        self._session_factory = session_factory
        self._router = router
        self._min_confidence = min_confidence
        self._top_k = top_k

    # ------------------------------------------------------------------ retrieval

    async def retrieve(self, user_id: uuid.UUID, query: str) -> MemoryContext:
        async with self._session_factory() as session, session.begin():
            facts = (
                await session.scalars(
                    select(MemoryFact)
                    .where(MemoryFact.user_id == user_id, MemoryFact.invalid_at.is_(None))
                    .order_by(MemoryFact.key)
                )
            ).all()
            if facts:
                await session.execute(
                    update(MemoryFact)
                    .where(MemoryFact.id.in_([f.id for f in facts]))
                    .values(last_used_at=utcnow(), use_count=MemoryFact.use_count + 1)
                )
        metrics.MEMORY_RETRIEVALS.labels(kind="facts").inc()
        episodes = await self._similar_episodes(user_id, query)
        return MemoryContext(facts=[_view(f) for f in facts], episodes=episodes)

    async def _similar_episodes(self, user_id: uuid.UUID, query: str) -> list[EpisodeView]:
        """Cosine similarity × exponential recency decay; falls back to recency alone."""
        now = utcnow()
        try:
            [vector] = await self._router.embed([query])
        except AppError:
            logger.warning("embedding unavailable, episodes ranked by recency only")
            vector = None
        async with self._session_factory() as session:
            if vector is not None:
                distance = MemoryEpisode.embedding.cosine_distance(vector)
                rows = (
                    await session.execute(
                        select(MemoryEpisode, distance.label("distance"))
                        .where(
                            MemoryEpisode.user_id == user_id,
                            MemoryEpisode.embedding.is_not(None),
                        )
                        .order_by(distance)
                        .limit(self._top_k * 3)
                    )
                ).all()
                scored = [
                    (episode, (1 - float(dist)) * _decay(now - episode.created_at))
                    for episode, dist in rows
                ]
                metrics.MEMORY_RETRIEVALS.labels(kind="episodes_vector").inc()
            else:
                recent = (
                    await session.scalars(
                        select(MemoryEpisode)
                        .where(MemoryEpisode.user_id == user_id)
                        .order_by(MemoryEpisode.created_at.desc())
                        .limit(self._top_k)
                    )
                ).all()
                scored = [(episode, _decay(now - episode.created_at)) for episode in recent]
                metrics.MEMORY_RETRIEVALS.labels(kind="episodes_recency").inc()
        scored.sort(key=lambda item: item[1], reverse=True)
        return [
            EpisodeView(id=e.id, summary=e.summary, created_at=e.created_at, score=round(s, 4))
            for e, s in scored[: self._top_k]
            if s > 0.2
        ]

    # --------------------------------------------------------------------- writes

    async def upsert_facts(
        self, user_id: uuid.UUID, run_id: uuid.UUID, facts: Sequence[ExtractedFact]
    ) -> FactWriteResult:
        result = FactWriteResult()
        accepted = [f for f in facts if f.confidence >= self._min_confidence]
        result.skipped = len(facts) - len(accepted)
        if not accepted:
            return result
        try:
            vectors: list[list[float] | None] = list(
                await self._router.embed([f.statement for f in accepted])
            )
        except AppError:
            logger.warning("embedding unavailable, facts stored without vectors")
            vectors = [None] * len(accepted)
        for fact, vector in zip(accepted, vectors, strict=True):
            for attempt in range(2):
                try:
                    outcome = await self._upsert_one(user_id, run_id, fact, vector)
                    break
                except IntegrityError:
                    # A concurrent writer created the active fact for this key; retry once.
                    if attempt == 1:
                        raise
            setattr(result, outcome, getattr(result, outcome) + 1)
            metrics.MEMORY_FACTS_WRITTEN.labels(operation=outcome).inc()
        return result

    async def _upsert_one(
        self,
        user_id: uuid.UUID,
        run_id: uuid.UUID,
        fact: ExtractedFact,
        vector: list[float] | None,
    ) -> str:
        now = utcnow()
        value = fact.value.strip()
        async with self._session_factory() as session, session.begin():
            current = await session.scalar(
                select(MemoryFact)
                .where(
                    MemoryFact.user_id == user_id,
                    MemoryFact.key == fact.key,
                    MemoryFact.invalid_at.is_(None),
                )
                .with_for_update()
            )
            if current is not None and (
                current.value.casefold() == value.casefold() or current.source_run_id == run_id
            ):
                # Same knowledge (or a replay of this run after a crash): reinforce only.
                current.confidence = max(current.confidence, fact.confidence)
                current.last_used_at = now
                return "unchanged"
            new_id = uuid.uuid4()
            if current is not None:
                current.invalid_at = now
                current.superseded_by = new_id
                await session.flush()
            session.add(
                MemoryFact(
                    id=new_id,
                    user_id=user_id,
                    key=fact.key,
                    value=value,
                    statement=fact.statement.strip(),
                    embedding=vector,
                    confidence=fact.confidence,
                    source_run_id=run_id,
                    valid_from=now,
                )
            )
            return "superseded" if current is not None else "created"

    async def add_episode(
        self,
        user_id: uuid.UUID,
        session_id: uuid.UUID,
        run_id: uuid.UUID,
        summary: str,
    ) -> None:
        try:
            [vector] = await self._router.embed([summary])
            embedding: list[float] | None = vector
        except AppError:
            embedding = None
        async with self._session_factory() as session, session.begin():
            await session.execute(
                pg_insert(MemoryEpisode)
                .values(
                    id=uuid.uuid4(),
                    user_id=user_id,
                    session_id=session_id,
                    run_id=run_id,
                    summary=summary,
                    embedding=embedding,
                    created_at=utcnow(),
                )
                .on_conflict_do_nothing(index_elements=[MemoryEpisode.run_id])
            )

    # ----------------------------------------------------------------- management

    async def list_facts(self, user_id: uuid.UUID, *, include_history: bool) -> list[FactView]:
        statement = select(MemoryFact).where(MemoryFact.user_id == user_id)
        if not include_history:
            statement = statement.where(MemoryFact.invalid_at.is_(None))
        async with self._session_factory() as session:
            rows = await session.scalars(
                statement.order_by(MemoryFact.key, MemoryFact.valid_from.desc())
            )
            return [_view(f) for f in rows]

    async def delete_fact(self, user_id: uuid.UUID, fact_id: uuid.UUID) -> bool:
        """Hard delete on user request (right to be forgotten), including its history chain."""
        async with self._session_factory() as session, session.begin():
            fact = await session.scalar(
                select(MemoryFact).where(MemoryFact.id == fact_id, MemoryFact.user_id == user_id)
            )
            if fact is None:
                return False
            await session.execute(
                delete(MemoryFact).where(MemoryFact.user_id == user_id, MemoryFact.key == fact.key)
            )
            return True

    async def prune_episodes(self, retention_days: int) -> int:
        cutoff = utcnow() - timedelta(days=retention_days)
        async with self._session_factory() as session, session.begin():
            result = await session.execute(
                delete(MemoryEpisode).where(MemoryEpisode.created_at < cutoff)
            )
            return int(getattr(result, "rowcount", 0) or 0)


def _decay(age: timedelta) -> float:
    days = max(age.total_seconds() / 86400, 0)
    return math.exp(-math.log(2) * days / EPISODE_HALF_LIFE_DAYS)
