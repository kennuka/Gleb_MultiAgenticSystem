"""Model router: role → (provider, model), concurrency limits, accounting, tracing.

Agents never name a model. They ask for a role (`fast`, `main`, `validator`, `judge`);
the router resolves it from settings, enforces per-provider concurrency, records tokens,
latency and cost (Prometheus + the current NodeRun via a context variable) and opens an
OpenTelemetry span with GenAI / OpenInference attributes.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, TypeVar

from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode
from pydantic import BaseModel, ValidationError

from app.config import LLMRole, Settings
from app.core import metrics
from app.exceptions import AppError, LLMInvalidResponseError
from app.llm.types import ChatProvider, ChatRequest, ChatResult, EmbeddingProvider, Message

logger = logging.getLogger(__name__)
tracer = trace.get_tracer("dogma.llm")

T = TypeVar("T", bound=BaseModel)
_CONTENT_LIMIT = 8000
_FAMILY_RE = re.compile(r"^(?:[\w.-]+/)?([a-z]+)")


@dataclass(slots=True)
class LLMCallRecord:
    role: str
    provider: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    latency_ms: int
    cost_usd: Decimal
    ok: bool
    error: str | None = None


@dataclass(slots=True)
class CallLog:
    """Collects LLM calls made while a NodeRun executes."""

    calls: list[LLMCallRecord] = field(default_factory=list)

    @property
    def prompt_tokens(self) -> int:
        return sum(c.prompt_tokens for c in self.calls)

    @property
    def completion_tokens(self) -> int:
        return sum(c.completion_tokens for c in self.calls)

    @property
    def cost_usd(self) -> Decimal:
        return sum((c.cost_usd for c in self.calls), Decimal(0))

    @property
    def models(self) -> list[str]:
        return list(dict.fromkeys(c.model for c in self.calls))


_call_log: ContextVar[CallLog | None] = ContextVar("llm_call_log", default=None)


@contextmanager
def capture_calls() -> Iterator[CallLog]:
    log = CallLog()
    token = _call_log.set(log)
    try:
        yield log
    finally:
        _call_log.reset(token)


def model_family(model: str) -> str:
    """`qwen3.5:9b` → `qwen`, `gemma4:e4b` → `gemma`, `openai/gpt-4o` → `gpt`."""
    match = _FAMILY_RE.match(model.lower())
    return match.group(1) if match else model.lower()


class StructuredOutputError(LLMInvalidResponseError):
    pass


class LLMRouter:
    def __init__(
        self,
        settings: Settings,
        providers: dict[str, ChatProvider],
        embedder: EmbeddingProvider,
    ) -> None:
        self._settings = settings
        self._providers = providers
        self._embedder = embedder
        self._limits = {name: asyncio.Semaphore(settings.llm_max_concurrency) for name in providers}
        if model_family(self.model_for("validator")) == model_family(self.model_for("main")):
            logger.warning(
                "validator uses the same model family as the generator",
                extra={"main": self.model_for("main"), "validator": self.model_for("validator")},
            )

    def model_for(self, role: LLMRole) -> str:
        return self._settings.role_model(role)

    def provider_for(self, role: LLMRole) -> str:
        return self._settings.role_provider(role)

    async def chat(self, role: LLMRole, request: ChatRequest) -> ChatResult:
        provider_name = self.provider_for(role)
        provider = self._providers[provider_name]
        model = self.model_for(role)
        with tracer.start_as_current_span(f"llm.chat {model}") as span:
            span.set_attributes(
                {
                    "openinference.span.kind": "LLM",
                    "gen_ai.operation.name": "chat",
                    "gen_ai.system": provider_name,
                    "gen_ai.request.model": model,
                    "gen_ai.request.temperature": request.temperature,
                    "llm.model_name": model,
                    "llm.provider": provider_name,
                    "llm.role": role,
                    "llm.tools": json.dumps([t.name for t in request.tools]),
                }
            )
            if self._settings.otel_capture_content:
                span.set_attribute("input.value", _truncate(_render(request.messages)))
                span.set_attribute("input.mime_type", "text/plain")
            started = time.perf_counter()
            try:
                async with self._limits[provider_name]:
                    result = await provider.chat(model, request)
            except AppError as exc:
                latency_ms = int((time.perf_counter() - started) * 1000)
                self._record(role, provider_name, model, None, latency_ms, error=exc.code)
                span.set_status(Status(StatusCode.ERROR, exc.code))
                raise
            cost = self._cost(model, result)
            self._record(role, provider_name, model, result, result.latency_ms, cost=cost)
            span.set_attributes(
                {
                    "gen_ai.response.model": result.model,
                    "gen_ai.usage.input_tokens": result.usage.prompt_tokens,
                    "gen_ai.usage.output_tokens": result.usage.completion_tokens,
                    "llm.token_count.prompt": result.usage.prompt_tokens,
                    "llm.token_count.completion": result.usage.completion_tokens,
                    "llm.token_count.total": result.usage.total_tokens,
                    "llm.cost_usd": float(cost),
                    "llm.tool_calls": json.dumps([c.name for c in result.tool_calls]),
                }
            )
            if self._settings.otel_capture_content:
                output = result.content or json.dumps(
                    [c.as_payload() for c in result.tool_calls], ensure_ascii=False
                )
                span.set_attribute("output.value", _truncate(output))
            return result

    async def structured(
        self,
        role: LLMRole,
        messages: list[Message],
        schema: type[T],
        *,
        repair_attempts: int = 1,
    ) -> tuple[T, ChatResult]:
        """Chat with JSON-Schema constrained output, validated by Pydantic."""
        conversation = list(messages)
        json_schema = schema.model_json_schema()
        for attempt in range(repair_attempts + 1):
            result = await self.chat(
                role,
                ChatRequest(
                    messages=conversation,
                    json_schema=json_schema,
                    temperature=self._settings.llm_temperature,
                ),
            )
            try:
                return schema.model_validate_json(_extract_json(result.content)), result
            except (ValidationError, ValueError) as exc:
                metrics.LLM_INVALID_OUTPUT.labels(role=role, kind="schema").inc()
                logger.warning(
                    "structured output rejected",
                    extra={"role": role, "attempt": attempt + 1, "problem": str(exc)[:300]},
                )
                conversation = [
                    *conversation,
                    {"role": "assistant", "content": result.content},
                    {
                        "role": "user",
                        "content": "Ответ не соответствует JSON-схеме: "
                        f"{str(exc)[:500]}. Верни только корректный JSON.",
                    },
                ]
        raise StructuredOutputError()

    async def embed(self, texts: list[str]) -> list[list[float]]:
        model = self._settings.embedding_model
        provider_name = self._settings.embedding_provider
        with tracer.start_as_current_span(f"llm.embed {model}") as span:
            span.set_attributes(
                {
                    "openinference.span.kind": "EMBEDDING",
                    "embedding.model_name": model,
                    "gen_ai.operation.name": "embeddings",
                    "llm.role": "embedding",
                    "embedding.count": len(texts),
                }
            )
            started = time.perf_counter()
            try:
                async with self._limits.get(provider_name, asyncio.Semaphore(1)):
                    vectors = await self._embedder.embed(model, texts)
            except AppError as exc:
                metrics.LLM_REQUESTS.labels(
                    role="embedding", model=model, provider=provider_name, status="error"
                ).inc()
                span.set_status(Status(StatusCode.ERROR, exc.code))
                raise
            elapsed = time.perf_counter() - started
            metrics.LLM_REQUESTS.labels(
                role="embedding", model=model, provider=provider_name, status="ok"
            ).inc()
            metrics.LLM_LATENCY.labels(role="embedding", model=model).observe(elapsed)
            return vectors

    def _cost(self, model: str, result: ChatResult) -> Decimal:
        price = self._settings.llm_pricing.get(model)
        if not price:
            return Decimal(0)
        cost = (
            Decimal(str(price.get("input", 0))) * result.usage.prompt_tokens
            + Decimal(str(price.get("output", 0))) * result.usage.completion_tokens
        ) / Decimal(1_000_000)
        return cost.quantize(Decimal("0.000001"))

    @staticmethod
    def _record(
        role: str,
        provider: str,
        model: str,
        result: ChatResult | None,
        latency_ms: int,
        *,
        cost: Decimal = Decimal(0),
        error: str | None = None,
    ) -> None:
        ok = result is not None
        metrics.LLM_REQUESTS.labels(
            role=role, model=model, provider=provider, status="ok" if ok else "error"
        ).inc()
        metrics.LLM_LATENCY.labels(role=role, model=model).observe(latency_ms / 1000)
        prompt = result.usage.prompt_tokens if result else 0
        completion = result.usage.completion_tokens if result else 0
        if result is not None:
            metrics.LLM_TOKENS.labels(role=role, model=model, kind="prompt").inc(prompt)
            metrics.LLM_TOKENS.labels(role=role, model=model, kind="completion").inc(completion)
            metrics.LLM_COST.labels(role=role, model=model).inc(float(cost))
        log = _call_log.get()
        if log is not None:
            log.calls.append(
                LLMCallRecord(
                    role=role,
                    provider=provider,
                    model=model,
                    prompt_tokens=prompt,
                    completion_tokens=completion,
                    latency_ms=latency_ms,
                    cost_usd=cost,
                    ok=ok,
                    error=error,
                )
            )


_SYSTEM_PREVIEW = 600


def _render(messages: list[Message]) -> str:
    """Span preview: the (long, static) system prompt is shortened, the rest is kept."""
    parts = []
    for message in messages:
        content = message["content"]
        if message["role"] == "system" and len(content) > _SYSTEM_PREVIEW:
            content = content[:_SYSTEM_PREVIEW] + " …[system prompt truncated]"
        parts.append(f"[{message['role']}] {content}")
    return "\n".join(parts)


def _truncate(text: str) -> str:
    return text if len(text) <= _CONTENT_LIMIT else text[: _CONTENT_LIMIT - 1] + "…"


def _extract_json(text: str) -> str:
    """Models sometimes wrap JSON in ``` fences or add a preamble; keep the object only."""
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = stripped.strip("`")
        stripped = stripped.split("\n", 1)[1] if "\n" in stripped else stripped
    start, end = stripped.find("{"), stripped.rfind("}")
    if start == -1 or end < start:
        raise ValueError("в ответе нет JSON-объекта")
    return stripped[start : end + 1]


def build_router(settings: Settings) -> tuple[LLMRouter, list[Any]]:
    """Create providers from settings; returns the router and closables."""
    from app.llm.ollama import OllamaProvider
    from app.llm.openai_compat import OpenAICompatibleProvider

    ollama = OllamaProvider(
        settings.ollama_base_url,
        timeout=settings.llm_timeout_seconds,
        num_ctx=settings.llm_num_ctx,
        keep_alive=settings.llm_keep_alive,
    )
    providers: dict[str, Any] = {"ollama": ollama}
    closables: list[Any] = [ollama]
    uses_openai = any(
        settings.role_provider(r) == "openai" for r in ("fast", "main", "validator", "judge")
    )
    if uses_openai or settings.embedding_provider == "openai":
        openai_provider = OpenAICompatibleProvider(
            base_url=settings.openai_base_url,
            api_key=settings.openai_api_key.get_secret_value(),
            timeout=settings.llm_timeout_seconds,
        )
        providers["openai"] = openai_provider
        closables.append(openai_provider)
    embedder = providers[settings.embedding_provider]
    return LLMRouter(settings, providers, embedder), closables
