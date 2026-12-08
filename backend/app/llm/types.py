"""Provider-independent chat types shared by the router, providers and agents."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, NotRequired, Protocol, TypedDict

Role = Literal["system", "user", "assistant", "tool"]


class ToolCallPayload(TypedDict):
    id: str
    name: str
    arguments: str  # JSON text, exactly as the model produced it


class Message(TypedDict):
    role: Role
    content: str
    tool_calls: NotRequired[list[ToolCallPayload]]
    tool_call_id: NotRequired[str]
    name: NotRequired[str]


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]

    def as_openai(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


@dataclass(frozen=True, slots=True)
class ToolCall:
    id: str
    name: str
    arguments: str

    def as_payload(self) -> ToolCallPayload:
        return {"id": self.id, "name": self.name, "arguments": self.arguments}


@dataclass(frozen=True, slots=True)
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass(frozen=True, slots=True)
class ChatResult:
    content: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    model: str = ""
    latency_ms: int = 0


@dataclass(frozen=True, slots=True)
class ChatRequest:
    messages: list[Message]
    tools: list[ToolSpec] = field(default_factory=list)
    json_schema: dict[str, Any] | None = None  # structured output (Ollama `format`)
    temperature: float = 0.0
    max_tokens: int | None = None


class ChatProvider(Protocol):
    """One backend (Ollama, OpenAI-compatible API) serving chat completions."""

    name: str

    async def chat(self, model: str, request: ChatRequest) -> ChatResult: ...


class EmbeddingProvider(Protocol):
    name: str

    async def embed(self, model: str, texts: list[str]) -> list[list[float]]: ...
