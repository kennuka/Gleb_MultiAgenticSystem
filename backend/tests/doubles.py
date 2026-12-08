"""Test doubles for the LLM protocols (tests only; production uses real providers)."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Callable
from typing import Any

from app.config import Settings
from app.llm.router import LLMRouter
from app.llm.types import ChatRequest, ChatResult, ToolCall, Usage

Reply = ChatResult | Exception | Callable[[str, ChatRequest], ChatResult]
DIMENSIONS = 1024


def text_reply(content: str, tokens: tuple[int, int] = (50, 20)) -> ChatResult:
    return ChatResult(content=content, usage=Usage(*tokens), model="scripted", latency_ms=5)


def json_reply(payload: dict[str, Any]) -> ChatResult:
    return text_reply(json.dumps(payload, ensure_ascii=False))


def tool_reply(name: str, arguments: dict[str, Any], call_id: str = "call_1") -> ChatResult:
    return ChatResult(
        content="",
        tool_calls=[
            ToolCall(id=call_id, name=name, arguments=json.dumps(arguments, ensure_ascii=False))
        ],
        usage=Usage(80, 30),
        model="scripted",
        latency_ms=7,
    )


def bag_of_words_vector(text: str) -> list[float]:
    """Deterministic embedding: hashed bag of words, L2-normalised (similar texts → close)."""
    vector = [0.0] * DIMENSIONS
    for word in re.findall(r"\w+", text.lower()):
        index = int(hashlib.md5(word.encode()).hexdigest(), 16) % DIMENSIONS
        vector[index] += 1.0
    norm = math.sqrt(sum(v * v for v in vector)) or 1.0
    return [v / norm for v in vector]


class ScriptedProvider:
    """Replies are consumed per role-model: {model: [reply, ...]}; '*' matches any model."""

    name = "ollama"

    def __init__(self, script: dict[str, list[Reply]] | None = None) -> None:
        self.script = {k: list(v) for k, v in (script or {}).items()}
        self.calls: list[tuple[str, ChatRequest]] = []
        self.embed_calls: list[list[str]] = []
        self.embed_error: Exception | None = None

    def add(self, model: str, *replies: Reply) -> None:
        self.script.setdefault(model, []).extend(replies)

    async def chat(self, model: str, request: ChatRequest) -> ChatResult:
        self.calls.append((model, request))
        queue = self.script.get(model) or self.script.get("*")
        if not queue:
            raise AssertionError(f"no scripted reply for model {model}")
        reply = queue.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if callable(reply):
            return reply(model, request)
        return reply

    async def embed(self, model: str, texts: list[str]) -> list[list[float]]:
        self.embed_calls.append(texts)
        if self.embed_error is not None:
            raise self.embed_error
        return [bag_of_words_vector(t) for t in texts]

    def models_called(self) -> list[str]:
        return [model for model, _ in self.calls]


def make_router(
    settings: Settings, provider: ScriptedProvider | None = None
) -> tuple[LLMRouter, ScriptedProvider]:
    provider = provider or ScriptedProvider()
    providers: dict[str, Any] = {"ollama": provider, "openai": provider}
    return LLMRouter(settings, providers, provider), provider
