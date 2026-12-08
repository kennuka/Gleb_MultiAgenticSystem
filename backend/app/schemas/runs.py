"""Runs, NodeRuns, feedback and memory schemas."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

MAX_MESSAGE_LENGTH = 1000


class RunCreate(BaseModel):
    message: str = Field(
        min_length=1,
        max_length=MAX_MESSAGE_LENGTH,
        description="Запрос в свободной форме на русском языке",
        examples=["Подбери двушку в Самолёте до 9 млн и посчитай ипотеку с взносом 20%"],
    )

    @field_validator("message")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Сообщение не должно быть пустым")
        return stripped


class NodeRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    node: str
    seq: int
    attempt: int
    status: str
    input: dict[str, Any] | None
    output: dict[str, Any] | None
    error: str | None
    model: str | None
    prompt_tokens: int
    completion_tokens: int
    latency_ms: int | None
    span_id: str | None
    started_at: datetime
    finished_at: datetime | None


class RunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    session_id: uuid.UUID
    status: str
    input: str
    result: dict[str, Any] | None
    error_code: str | None
    error_message: str | None
    attempt: int
    trace_id: str | None
    total_tokens: int
    cost_usd: Decimal
    cancel_requested: bool
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    feedback_score: int | None = None


class RunDetail(RunOut):
    node_runs: list[NodeRunOut]


class FeedbackIn(BaseModel):
    score: Literal[-1, 1]
    comment: str | None = Field(default=None, max_length=1000)


class FactOut(BaseModel):
    id: uuid.UUID
    key: str
    value: str
    statement: str
    confidence: float
    valid_from: datetime
    invalid_at: datetime | None
