"""`run_python`: delegate ad-hoc calculations to the isolated sandbox service."""

from __future__ import annotations

from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, Field

from app.core import metrics
from app.tools.base import Fact, ToolContext, ToolResult, dumps, number_fact

MAX_FACTS = 30


class RunPythonArgs(BaseModel):
    model_config = ConfigDict(extra="ignore")

    code: str = Field(
        min_length=1,
        max_length=4000,
        description="Python-код. Данные — в переменной data, ответ присвой переменной result. "
        "Разрешены только math, statistics, json, decimal, datetime, fractions, itertools, "
        "functools, collections.",
    )
    data: Any = Field(
        default=None, description="JSON-данные для расчёта (из результатов инструментов)"
    )


class RunPythonTool:
    name = "run_python"
    description = (
        "Выполнить небольшой расчёт на Python в изолированной песочнице без сети и файлов, "
        "если нужного расчёта нет среди других инструментов."
    )
    args_model: type[BaseModel] = RunPythonArgs
    cacheable = False

    def __init__(self, http_client: httpx.AsyncClient | None = None) -> None:
        self._client = http_client
        self._calls = 0

    async def run(self, args: RunPythonArgs, ctx: ToolContext) -> ToolResult:
        client = self._client or httpx.AsyncClient(
            base_url=ctx.settings.sandbox_url, timeout=ctx.settings.sandbox_timeout_seconds
        )
        try:
            response = await client.post("/execute", json={"code": args.code, "data": args.data})
            response.raise_for_status()
            body = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            metrics.SANDBOX_EXECUTIONS.labels(status="unavailable").inc()
            return ToolResult(ok=False, content=f"Песочница недоступна: {type(exc).__name__}")
        finally:
            if self._client is None:
                await client.aclose()
        if body.get("rejected"):
            metrics.SANDBOX_EXECUTIONS.labels(status="rejected").inc()
            return ToolResult(ok=False, content=str(body.get("error")))
        if not body.get("ok"):
            metrics.SANDBOX_EXECUTIONS.labels(status="error").inc()
            return ToolResult(ok=False, content=f"Ошибка выполнения: {body.get('error')}")
        metrics.SANDBOX_EXECUTIONS.labels(status="ok").inc()
        self._calls += 1
        result = body.get("result")
        payload = {"result": result, "stdout": body.get("stdout", "")}
        return ToolResult(
            ok=True, content=dumps(payload), data=payload, facts=_facts(result, self._calls)
        )


def _facts(result: Any, call: int, prefix: str = "") -> list[Fact]:
    """Numbers in the result become facts so the writer may cite them."""
    base = f"python:{call}"
    facts: list[Fact] = []

    def walk(value: Any, path: str) -> None:
        if len(facts) >= MAX_FACTS:
            return
        if isinstance(value, bool):
            return
        if isinstance(value, int | float):
            key = f"{base}.{path}" if path else f"{base}.result"
            facts.append(
                number_fact(key, f"расчёт: {path or 'результат'}", value, None, "run_python")
            )
        elif isinstance(value, dict):
            for k, v in value.items():
                walk(v, f"{path}.{k}" if path else str(k))
        elif isinstance(value, list):
            for i, v in enumerate(value[:10]):
                walk(v, f"{path}[{i}]")

    walk(result, prefix)
    return facts
