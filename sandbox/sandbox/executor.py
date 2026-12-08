"""Runs agent code in a resource-limited subprocess."""

from __future__ import annotations

import asyncio
import contextlib
import json
import resource
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sandbox.policy import check

CHILD = Path(__file__).with_name("child.py")
MEMORY_LIMIT_BYTES = 256 * 1024 * 1024
MAX_OUTPUT_BYTES = 1_000_000


@dataclass(frozen=True, slots=True)
class Execution:
    ok: bool
    result: Any
    stdout: str
    error: str | None
    duration_ms: int


def _limit_resources(cpu_seconds: int) -> None:
    resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY_LIMIT_BYTES, MEMORY_LIMIT_BYTES))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))  # no file writes
    resource.setrlimit(resource.RLIMIT_NOFILE, (16, 16))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


async def execute(code: str, data: Any, *, timeout_seconds: float) -> Execution:
    started = time.perf_counter()
    check(code)  # raises PolicyViolation before anything runs
    cpu = max(1, int(timeout_seconds))
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        "-S",
        str(CHILD),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env={},
        cwd="/tmp",
        preexec_fn=lambda: _limit_resources(cpu),
    )
    payload = json.dumps({"code": code, "data": data}, ensure_ascii=False).encode()
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(payload), timeout_seconds)
    except TimeoutError:
        # RLIMIT_CPU may have killed the child at the same moment.
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        await process.wait()
        return Execution(False, None, "", f"превышено время выполнения {timeout_seconds:g} с", _ms(started))
    if len(stdout) > MAX_OUTPUT_BYTES:
        return Execution(False, None, "", "слишком большой результат", _ms(started))
    try:
        response = json.loads(stdout.decode() or "{}")
    except ValueError:
        reason = "процесс завершён лимитом ресурсов" if process.returncode else "некорректный вывод"
        detail = stderr.decode(errors="replace")[-300:]
        return Execution(False, None, "", f"{reason}: {detail}".strip(), _ms(started))
    return Execution(
        ok=bool(response.get("ok")),
        result=response.get("result"),
        stdout=str(response.get("stdout") or ""),
        error=response.get("error"),
        duration_ms=_ms(started),
    )


def _ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)
