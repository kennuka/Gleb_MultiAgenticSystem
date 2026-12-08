"""Run events over Redis pub/sub (consumed by the SSE endpoint)."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

from redis.asyncio import Redis


def channel(run_id: uuid.UUID | str) -> str:
    return f"run:{run_id}"


async def publish(redis: Redis, run_id: uuid.UUID | str, event: dict[str, Any]) -> None:
    await redis.publish(channel(run_id), json.dumps(event, ensure_ascii=False, default=str))


async def subscribe(
    redis: Redis, run_id: uuid.UUID | str, *, poll_seconds: float = 15.0
) -> AsyncIterator[dict[str, Any] | None]:
    """Yield events; yields None every `poll_seconds` without events (SSE keep-alive)."""
    pubsub = redis.pubsub()
    await pubsub.subscribe(channel(run_id))
    try:
        while True:
            message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=poll_seconds)
            if message is None:
                yield None
                continue
            data = message.get("data")
            if isinstance(data, bytes):
                data = data.decode()
            yield json.loads(data)
    finally:
        await pubsub.unsubscribe(channel(run_id))
        await pubsub.aclose()
