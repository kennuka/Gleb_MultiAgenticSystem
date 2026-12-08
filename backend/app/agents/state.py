"""Graph state (L0 working memory). JSON-friendly so LangGraph can checkpoint it."""

from __future__ import annotations

from typing import Any, Literal, TypedDict

from pydantic import BaseModel, Field

from app.tools.base import Fact

Intent = Literal[
    "search", "mortgage", "compare", "market", "complex_info", "smalltalk", "off_topic"
]
SearchStatus = Literal["ok", "no_results", "clarification", "contradiction", "off_topic"]
AnswerSource = Literal["writer", "fallback", "clarification", "template"]


class Plan(BaseModel):
    intent: Intent = Field(description="Главное намерение пользователя")
    needs_search: bool = Field(description="Нужен ли поиск квартир в каталоге")
    needs_analysis: bool = Field(
        description="Нужны ли расчёты: ипотека, статистика цен, сравнение квартир"
    )
    complexity: Literal["simple", "complex"] = Field(
        description="simple — одно-два явных условия; complex — много условий, ссылки на "
        "прошлые ответы, несколько шагов"
    )
    use_profile: bool = Field(
        description="Использовать ли факты о пользователе из памяти (бюджет, город), если в "
        "сообщении их нет"
    )
    skills: list[str] = Field(default_factory=list, description="Имена подходящих скиллов")
    reasoning: str = Field(default="", max_length=400, description="Коротко: почему такой план")


class Verdict(BaseModel):
    verdict: Literal["approve", "revise"]
    issues: list[str] = Field(default_factory=list, description="Конкретные проблемы ответа")
    score: int = Field(ge=1, le=5, description="Качество ответа: 5 — отлично, 1 — плохо")


class AgentState(TypedDict, total=False):
    # identity
    run_id: str
    user_id: str
    session_id: str
    message: str
    # context (load_context)
    history: str
    memory: str
    profile: dict[str, str]
    freshness: dict[str, Any]
    complexes: list[str]
    cities: list[str]
    # planning and work
    plan: dict[str, Any]
    search: dict[str, Any]
    analysis: list[dict[str, Any]]
    facts: list[dict[str, Any]]
    # answer
    draft: str
    revisions: int
    feedback: list[str]
    verdict: dict[str, Any]
    answer: str
    answer_source: AnswerSource
    needs_input: bool
    memory_report: dict[str, Any]


def facts_of(state: AgentState) -> list[Fact]:
    return [Fact.model_validate(f) for f in state.get("facts", [])]


def merge_facts(state: AgentState, new: list[Fact]) -> list[dict[str, Any]]:
    """Add facts to the ledger; a later value for the same key replaces the earlier one."""
    merged = {f["key"]: f for f in state.get("facts", [])}
    for fact in new:
        merged[fact.key] = fact.model_dump()
    return list(merged.values())


def plan_of(state: AgentState) -> Plan:
    return Plan.model_validate(state["plan"])
