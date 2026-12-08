"""Ollama provider over the native HTTP API (/api/chat, /api/embed).

The native API is used instead of the OpenAI-compatible one because it exposes
`think: false` (Qwen3.5 / Gemma 4 are reasoning models; reasoning tokens would only add
latency here), structured output via `format` = JSON Schema, and exact token counters.
"""

from __future__ import annotations

import json
import time
import uuid
from typing import Any

import httpx

from app.exceptions import LLMInvalidResponseError, LLMRateLimitedError, LLMUnavailableError
from app.llm.types import ChatRequest, ChatResult, Message, ToolCall, Usage

_NO_THINKING_SUPPORT = "does not support thinking"


class OllamaProvider:
    name = "ollama"

    def __init__(
        self,
        base_url: str,
        *,
        timeout: float,
        num_ctx: int,
        keep_alive: str,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._client = http_client or httpx.AsyncClient(
            base_url=base_url, timeout=httpx.Timeout(timeout, connect=10.0)
        )
        self._num_ctx = num_ctx
        self._keep_alive = keep_alive
        self._no_think_models: set[str] = set()

    async def aclose(self) -> None:
        await self._client.aclose()

    async def chat(self, model: str, request: ChatRequest) -> ChatResult:
        body: dict[str, Any] = {
            "model": model,
            "messages": [_to_ollama_message(m) for m in request.messages],
            "stream": False,
            "keep_alive": self._keep_alive,
            "options": {"temperature": request.temperature, "num_ctx": self._num_ctx},
        }
        if request.max_tokens is not None:
            body["options"]["num_predict"] = request.max_tokens
        if request.tools:
            body["tools"] = [tool.as_openai() for tool in request.tools]
        if request.json_schema is not None:
            body["format"] = request.json_schema
        if model not in self._no_think_models:
            body["think"] = False

        started = time.perf_counter()
        data = await self._post_chat(model, body)
        latency_ms = int((time.perf_counter() - started) * 1000)
        message = data.get("message")
        if not isinstance(message, dict):
            raise LLMInvalidResponseError()
        return ChatResult(
            content=str(message.get("content") or ""),
            tool_calls=_parse_tool_calls(message.get("tool_calls")),
            usage=Usage(
                prompt_tokens=int(data.get("prompt_eval_count") or 0),
                completion_tokens=int(data.get("eval_count") or 0),
            ),
            model=str(data.get("model") or model),
            latency_ms=latency_ms,
        )

    async def _post_chat(self, model: str, body: dict[str, Any]) -> dict[str, Any]:
        response = await self._post("/api/chat", body)
        if response.status_code == 400 and _NO_THINKING_SUPPORT in response.text:
            # Non-reasoning model: remember and retry without the flag.
            self._no_think_models.add(model)
            body.pop("think", None)
            response = await self._post("/api/chat", body)
        return _json_or_raise(response)

    async def embed(self, model: str, texts: list[str]) -> list[list[float]]:
        response = await self._post("/api/embed", {"model": model, "input": texts})
        data = _json_or_raise(response)
        embeddings = data.get("embeddings")
        if not isinstance(embeddings, list) or len(embeddings) != len(texts):
            raise LLMInvalidResponseError()
        return [[float(x) for x in vector] for vector in embeddings]

    async def _post(self, path: str, body: dict[str, Any]) -> httpx.Response:
        try:
            return await self._client.post(path, json=body)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise LLMUnavailableError(f"Ollama недоступна: {type(exc).__name__}") from exc


def _json_or_raise(response: httpx.Response) -> dict[str, Any]:
    if response.status_code == 429:
        raise LLMRateLimitedError()
    if response.status_code == 404:
        raise LLMUnavailableError(f"Модель не найдена в Ollama: {response.text[:200]}")
    if response.status_code >= 500:
        raise LLMUnavailableError(f"Ollama вернула {response.status_code}")
    if response.status_code >= 400:
        raise LLMInvalidResponseError()
    try:
        data = response.json()
    except ValueError as exc:
        raise LLMInvalidResponseError() from exc
    if not isinstance(data, dict):
        raise LLMInvalidResponseError()
    return data


def _to_ollama_message(message: Message) -> dict[str, Any]:
    result: dict[str, Any] = {"role": message["role"], "content": message["content"]}
    if "tool_calls" in message:
        result["tool_calls"] = [
            {"function": {"name": call["name"], "arguments": _loads_object(call["arguments"])}}
            for call in message["tool_calls"]
        ]
    if message["role"] == "tool" and "name" in message:
        result["tool_name"] = message["name"]
    return result


def _loads_object(arguments: str) -> dict[str, Any]:
    try:
        value = json.loads(arguments or "{}")
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def _parse_tool_calls(raw: object) -> list[ToolCall]:
    if not isinstance(raw, list):
        return []
    calls: list[ToolCall] = []
    for item in raw:
        function = item.get("function") if isinstance(item, dict) else None
        if not isinstance(function, dict) or not function.get("name"):
            continue
        arguments = function.get("arguments")
        text = arguments if isinstance(arguments, str) else json.dumps(arguments or {})
        call_id = item.get("id") if isinstance(item.get("id"), str) else None
        calls.append(
            ToolCall(
                id=call_id or f"call_{uuid.uuid4().hex[:12]}", name=function["name"], arguments=text
            )
        )
    return calls
