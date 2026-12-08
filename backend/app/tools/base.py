"""Tool protocol, facts (grounding ledger entries) and the execution registry."""

from __future__ import annotations

import hashlib
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Protocol

from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode
from pydantic import BaseModel, ValidationError
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.core import metrics
from app.llm.types import ToolSpec
from app.services.catalog_sync import catalog_version

logger = logging.getLogger(__name__)
tracer = trace.get_tracer("dogma.tools")


class Fact(BaseModel):
    """One verifiable value produced by a tool. Writers may only cite facts."""

    key: str  # "apartment:12.price", "mortgage:1.monthly_payment"
    label: str  # human-readable: "цена квартиры #12"
    number: float | None = None
    text: str | None = None
    unit: str | None = None  # "RUB", "m2", "RUB/m2", "%", "years", "pcs"
    source: str


def number_fact(
    key: str, label: str, value: int | float | Decimal, unit: str | None, source: str
) -> Fact:
    return Fact(key=key, label=label, number=float(value), unit=unit, source=source)


def text_fact(key: str, label: str, value: str, source: str) -> Fact:
    return Fact(key=key, label=label, text=value, source=source)


@dataclass(slots=True)
class ToolResult:
    ok: bool
    content: str  # what the model sees (compact JSON or an error explanation)
    data: dict[str, Any] = field(default_factory=dict)
    facts: list[Fact] = field(default_factory=list)


@dataclass(slots=True)
class ToolContext:
    settings: Settings
    session_factory: async_sessionmaker[AsyncSession]
    redis: Redis
    user_id: uuid.UUID | None = None


class Tool(Protocol):
    name: str
    description: str
    args_model: type[BaseModel]
    cacheable: bool

    async def run(self, args: Any, ctx: ToolContext) -> ToolResult: ...


def tool_spec(tool: Tool) -> ToolSpec:
    return ToolSpec(
        name=tool.name,
        description=tool.description,
        parameters=simplify_schema(tool.args_model.model_json_schema()),
    )


def simplify_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Flatten `anyOf: [T, null]` (Optional) and drop titles/defaults.

    Optional means "omit the key", which every tool-calling backend understands, while
    `anyOf` with null is rejected by some OpenAI-compatible servers.
    """
    properties: dict[str, Any] = {}
    for name, prop in schema.get("properties", {}).items():
        prop = {k: v for k, v in prop.items() if k not in ("title", "default")}
        variants = prop.pop("anyOf", None)
        if variants:
            non_null = [v for v in variants if v.get("type") != "null"]
            if len(non_null) == 1:
                prop.update(non_null[0])
        if prop.get("type") == "array" and isinstance(prop.get("items"), dict):
            prop["items"] = {k: v for k, v in prop["items"].items() if k != "title"}
        properties[name] = prop
    result: dict[str, Any] = {"type": "object", "properties": properties}
    if schema.get("required"):
        result["required"] = schema["required"]
    return result


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=_json_default, separators=(",", ":"))


def _json_default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


class ToolRegistry:
    def __init__(self, tools: list[Tool]) -> None:
        self._tools = {tool.name: tool for tool in tools}

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def specs(self, names: list[str]) -> list[ToolSpec]:
        return [tool_spec(self._tools[name]) for name in names]

    async def execute(
        self, name: str, raw_arguments: str | dict[str, Any], ctx: ToolContext
    ) -> ToolResult:
        tool = self._tools.get(name)
        if tool is None:
            metrics.TOOL_CALLS.labels(tool=name, status="unknown").inc()
            return ToolResult(ok=False, content=f"Неизвестный инструмент {name!r}.")
        with tracer.start_as_current_span(f"tool.{name}") as span:
            span.set_attribute("openinference.span.kind", "TOOL")
            span.set_attribute("tool.name", name)
            try:
                arguments = (
                    json.loads(raw_arguments or "{}")
                    if isinstance(raw_arguments, str)
                    else raw_arguments
                )
                if not isinstance(arguments, dict):
                    raise ValueError("аргументы должны быть JSON-объектом")
                args = tool.args_model.model_validate(arguments)
            except (ValueError, ValidationError) as exc:
                metrics.TOOL_CALLS.labels(tool=name, status="invalid_args").inc()
                span.set_status(Status(StatusCode.ERROR, "invalid_args"))
                return ToolResult(ok=False, content=f"Ошибка аргументов {name}: {_describe(exc)}")
            span.set_attribute("input.value", args.model_dump_json()[:2000])

            started = time.perf_counter()
            cache_key = await self._cache_key(tool, args, ctx) if tool.cacheable else None
            cached = await self._cache_get(ctx, cache_key, name)
            if cached is not None:
                result = cached
            else:
                result = await tool.run(args, ctx)
                if result.ok and cache_key is not None:
                    await self._cache_set(ctx, cache_key, result)
            elapsed = time.perf_counter() - started
            status = "ok" if result.ok else "error"
            metrics.TOOL_CALLS.labels(tool=name, status=status).inc()
            metrics.TOOL_DURATION.labels(tool=name).observe(elapsed)
            span.set_attribute("output.value", result.content[:2000])
            span.set_attribute("tool.facts", len(result.facts))
            if not result.ok:
                span.set_status(Status(StatusCode.ERROR, "tool_error"))
            return result

    @staticmethod
    async def _cache_key(tool: Tool, args: BaseModel, ctx: ToolContext) -> str:
        version = await catalog_version(ctx.redis)
        digest = hashlib.sha256(args.model_dump_json().encode()).hexdigest()[:24]
        return f"tool:{tool.name}:v{version}:{digest}"

    @staticmethod
    async def _cache_get(ctx: ToolContext, key: str | None, name: str) -> ToolResult | None:
        if key is None or ctx.settings.tool_cache_ttl_seconds == 0:
            return None
        raw = await ctx.redis.get(key)
        if raw is None:
            metrics.TOOL_CACHE.labels(tool=name, result="miss").inc()
            return None
        metrics.TOOL_CACHE.labels(tool=name, result="hit").inc()
        payload = json.loads(raw)
        return ToolResult(
            ok=True,
            content=payload["content"],
            data=payload["data"],
            facts=[Fact.model_validate(f) for f in payload["facts"]],
        )

    @staticmethod
    async def _cache_set(ctx: ToolContext, key: str, result: ToolResult) -> None:
        if ctx.settings.tool_cache_ttl_seconds == 0:
            return
        payload = {
            "content": result.content,
            "data": result.data,
            "facts": [f.model_dump() for f in result.facts],
        }
        await ctx.redis.set(key, dumps(payload), ex=ctx.settings.tool_cache_ttl_seconds)


def _describe(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        return "; ".join(
            f"{'.'.join(map(str, e['loc'])) or 'arguments'}: {e['msg']}" for e in exc.errors()
        )
    return str(exc)
