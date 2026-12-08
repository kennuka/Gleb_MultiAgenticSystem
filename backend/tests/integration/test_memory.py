import uuid
from collections.abc import AsyncIterator
from datetime import timedelta

import pytest
from redis.asyncio import Redis
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.db.models import MemoryEpisode, MemoryFact, Run, utcnow
from app.db.users import ChatRepository, UserRepository
from app.exceptions import LLMUnavailableError
from app.memory.long_term import ExtractedFact, LongTermMemory
from app.memory.short_term import ShortTermMemory, Turn
from tests.doubles import make_router


@pytest.fixture
async def user_and_chat(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[tuple[uuid.UUID, uuid.UUID]]:
    async with session_factory() as session, session.begin():
        user = await UserRepository(session).create(
            email=f"{uuid.uuid4().hex}@ex.com", password_hash="x", display_name="U"
        )
        chat = await ChatRepository(session).create_session(user.id, "t")
    yield user.id, chat.id


async def make_run(
    session_factory: async_sessionmaker[AsyncSession], user_id: uuid.UUID, chat_id: uuid.UUID
) -> uuid.UUID:
    async with session_factory() as session, session.begin():
        run = Run(user_id=user_id, session_id=chat_id, input="x", status="succeeded")
        session.add(run)
        await session.flush()
        return run.id


def fact(key: str, value: str, statement: str, confidence: float = 0.9) -> ExtractedFact:
    return ExtractedFact(key=key, value=value, statement=statement, confidence=confidence)  # type: ignore[arg-type]


async def test_short_term_rebuild_append_and_fold(
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    redis: Redis,
    user_and_chat: tuple[uuid.UUID, uuid.UUID],
) -> None:
    _, chat_id = user_and_chat
    async with session_factory() as session, session.begin():
        repo = ChatRepository(session)
        for i in range(6):
            await repo.add_message(chat_id, "user" if i % 2 == 0 else "assistant", f"m{i}")
    memory = ShortTermMemory(redis, session_factory, window=4, ttl_seconds=60)

    context = await memory.load(chat_id)  # cold: rebuilt from Postgres
    assert [t.content for t in context.turns] == ["m2", "m3", "m4", "m5"]
    assert await redis.llen(f"stm:{chat_id}") == 4

    await memory.append(chat_id, [Turn("user", "m6"), Turn("assistant", "m7")])
    warm = await memory.load(chat_id)
    assert [t.content for t in warm.turns] == ["m4", "m5", "m6", "m7"]

    summary, to_fold = await memory.turns_to_fold(chat_id)
    assert summary is None
    assert [m.content for m in to_fold] == ["m0", "m1"]
    await memory.set_summary(chat_id, "ищет студию", to_fold[-1].id)
    assert (await memory.turns_to_fold(chat_id))[1] == []
    assert (await memory.load(chat_id)).summary == "ищет студию"
    assert "Краткое содержание ранее: ищет студию" in (await memory.load(chat_id)).render()


async def test_short_term_excludes_current_run_message(
    session_factory: async_sessionmaker[AsyncSession],
    redis: Redis,
    user_and_chat: tuple[uuid.UUID, uuid.UUID],
) -> None:
    user_id, chat_id = user_and_chat
    run_id = await make_run(session_factory, user_id, chat_id)
    async with session_factory() as session, session.begin():
        await ChatRepository(session).add_message(chat_id, "user", "старое")
        await ChatRepository(session).add_message(chat_id, "user", "текущее", run_id=run_id)
    memory = ShortTermMemory(redis, session_factory, window=10, ttl_seconds=60)
    context = await memory.load(chat_id, exclude_run=run_id)
    assert [t.content for t in context.turns] == ["старое"]


async def test_facts_are_bitemporal(
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    user_and_chat: tuple[uuid.UUID, uuid.UUID],
) -> None:
    user_id, chat_id = user_and_chat
    router, _ = make_router(settings)
    memory = LongTermMemory(session_factory, router, min_confidence=0.6, top_k=5)
    run1 = await make_run(session_factory, user_id, chat_id)
    run2 = await make_run(session_factory, user_id, chat_id)

    first = await memory.upsert_facts(
        user_id,
        run1,
        [
            fact("budget_max", "7000000", "Бюджет — до 7 000 000 ₽"),
            fact("family", "2 детей", "У пользователя двое детей"),
            fact("other", "любит кошек", "Любит кошек", confidence=0.3),
        ],
    )
    assert (first.created, first.skipped) == (2, 1)

    replay = await memory.upsert_facts(
        user_id, run1, [fact("budget_max", "7500000", "Бюджет — до 7,5 млн")]
    )
    assert replay.unchanged == 1  # replay of the same run after a crash changes nothing

    second = await memory.upsert_facts(
        user_id, run2, [fact("budget_max", "10000000", "Бюджет — до 10 000 000 ₽")]
    )
    assert second.superseded == 1

    active = await memory.list_facts(user_id, include_history=False)
    assert {f.key: f.value for f in active} == {"budget_max": "10000000", "family": "2 детей"}
    history = await memory.list_facts(user_id, include_history=True)
    old = next(f for f in history if f.value == "7000000")
    assert old.invalid_at is not None

    context = await memory.retrieve(user_id, "двушка")
    assert [f.key for f in context.facts] == ["budget_max", "family"]
    assert "Бюджет — до 10 000 000 ₽" in context.render()

    async with session_factory() as session:
        used = await session.scalar(
            select(MemoryFact.use_count).where(MemoryFact.value == "10000000")
        )
    assert used == 1

    assert await memory.delete_fact(user_id, old.id) is True
    remaining = await memory.list_facts(user_id, include_history=True)
    assert all(f.key != "budget_max" for f in remaining)
    assert await memory.delete_fact(uuid.uuid4(), remaining[0].id) is False


async def test_episodes_ranked_by_similarity_and_recency(
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    user_and_chat: tuple[uuid.UUID, uuid.UUID],
) -> None:
    user_id, chat_id = user_and_chat
    router, provider = make_router(settings)
    memory = LongTermMemory(session_factory, router, min_confidence=0.6, top_k=2)
    summaries = [
        "искал двушку в Самолёте до 9 млн",
        "считал ипотеку на студию",
        "искал двушку в Рекорде",
    ]
    for text in summaries:
        run_id = await make_run(session_factory, user_id, chat_id)
        await memory.add_episode(user_id, chat_id, run_id, text)
        await memory.add_episode(user_id, chat_id, run_id, text)  # idempotent per run
    async with session_factory() as session, session.begin():
        await session.execute(
            update(MemoryEpisode)
            .where(MemoryEpisode.summary == "искал двушку в Рекорде")
            .values(created_at=utcnow() - timedelta(days=300))
        )
    context = await memory.retrieve(user_id, "двушку в Самолёте")
    assert context.episodes[0].summary == "искал двушку в Самолёте до 9 млн"
    assert len(context.episodes) <= 2

    provider.embed_error = LLMUnavailableError()
    fallback = await memory.retrieve(user_id, "что угодно")
    assert fallback.episodes  # recency ranking still works without embeddings

    assert await memory.prune_episodes(retention_days=180) == 1
