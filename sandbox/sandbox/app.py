"""Sandbox HTTP API: POST /execute {code, data} → result. No network, read-only FS."""

from __future__ import annotations

import asyncio
import os
from typing import Any

from fastapi import FastAPI
from pydantic import BaseModel, Field

from sandbox.executor import execute
from sandbox.policy import MAX_CODE_LENGTH, PolicyViolation

TIMEOUT_SECONDS = float(os.environ.get("SANDBOX_EXEC_TIMEOUT", "5"))
MAX_PARALLEL = int(os.environ.get("SANDBOX_MAX_PARALLEL", "4"))

app = FastAPI(title="DOGMA Agents sandbox", version="1.0.0")
_slots = asyncio.Semaphore(MAX_PARALLEL)


class ExecuteRequest(BaseModel):
    code: str = Field(min_length=1, max_length=MAX_CODE_LENGTH)
    data: Any = None


class ExecuteResponse(BaseModel):
    ok: bool
    result: Any = None
    stdout: str = ""
    error: str | None = None
    duration_ms: int = 0
    rejected: bool = False


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/execute", response_model=ExecuteResponse)
async def run(request: ExecuteRequest) -> ExecuteResponse:
    try:
        async with _slots:
            execution = await execute(request.code, request.data, timeout_seconds=TIMEOUT_SECONDS)
    except PolicyViolation as exc:
        return ExecuteResponse(ok=False, error=f"код отклонён политикой: {exc}", rejected=True)
    return ExecuteResponse(
        ok=execution.ok,
        result=execution.result,
        stdout=execution.stdout,
        error=execution.error,
        duration_ms=execution.duration_ms,
    )
