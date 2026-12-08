"""Any OpenAI-compatible endpoint: OpenAI, OpenRouter, DeepSeek, vLLM, SGLang, LM Studio."""

from __future__ import annotations

import time
from typing import Any

import openai

from app.exceptions import LLMInvalidResponseError, LLMRateLimitedError, LLMUnavailableError
from app.llm.types import ChatRequest, ChatResult, Message, ToolCall, Usage

_TRANSIENT_ERRORS = (openai.APIConnectionError, openai.APITimeoutError, openai.InternalServerError)


class OpenAICompatibleProvider:
    name = "openai"

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        timeout: float,
        client: openai.AsyncOpenAI | None = None,
    ) -> None:
        self._client = client or openai.AsyncOpenAI(
            api_key=api_key or "not-required",
            base_url=base_url or None,
            timeout=timeout,
            max_retries=0,  # retries belong to the orchestration layer (NodeRun attempts)
        )

    async def aclose(self) -> None:
        await self._client.close()

    async def chat(self, model: str, request: ChatRequest) -> ChatResult:
        params: dict[str, Any] = {
            "model": model,
            "messages": [_to_openai_message(m) for m in request.messages],
            "temperature": request.temperature,
        }
        if request.max_tokens is not None:
            params["max_tokens"] = request.max_tokens
        if request.tools:
            params["tools"] = [tool.as_openai() for tool in request.tools]
        if request.json_schema is not None:
            params["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "output", "schema": request.json_schema},
            }
        started = time.perf_counter()
        try:
            response = await self._client.chat.completions.create(**params)
        except openai.RateLimitError as exc:
            raise LLMRateLimitedError() from exc
        except _TRANSIENT_ERRORS as exc:
            raise LLMUnavailableError() from exc
        except openai.APIStatusError as exc:
            raise LLMUnavailableError(
                f"LLM-провайдер отклонил запрос ({exc.status_code}): проверьте модель и ключ"
            ) from exc
        latency_ms = int((time.perf_counter() - started) * 1000)
        if not response.choices:
            raise LLMInvalidResponseError()
        message = response.choices[0].message
        calls = [
            ToolCall(id=call.id, name=call.function.name, arguments=call.function.arguments or "")
            for call in (message.tool_calls or [])
            if getattr(call, "function", None) is not None
        ]
        usage = response.usage
        return ChatResult(
            content=message.content or "",
            tool_calls=calls,
            usage=Usage(
                prompt_tokens=usage.prompt_tokens if usage else 0,
                completion_tokens=usage.completion_tokens if usage else 0,
            ),
            model=response.model or model,
            latency_ms=latency_ms,
        )

    async def embed(self, model: str, texts: list[str]) -> list[list[float]]:
        try:
            response = await self._client.embeddings.create(model=model, input=texts)
        except openai.RateLimitError as exc:
            raise LLMRateLimitedError() from exc
        except (*_TRANSIENT_ERRORS, openai.APIStatusError) as exc:
            raise LLMUnavailableError() from exc
        return [list(item.embedding) for item in response.data]


def _to_openai_message(message: Message) -> dict[str, Any]:
    result: dict[str, Any] = {"role": message["role"], "content": message["content"]}
    if "tool_calls" in message:
        result["tool_calls"] = [
            {
                "id": call["id"],
                "type": "function",
                "function": {"name": call["name"], "arguments": call["arguments"]},
            }
            for call in message["tool_calls"]
        ]
        if not message["content"]:
            result["content"] = None
    if "tool_call_id" in message:
        result["tool_call_id"] = message["tool_call_id"]
    return result
