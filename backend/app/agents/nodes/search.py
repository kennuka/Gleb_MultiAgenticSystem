"""search_agent: text → validated filters → catalog search (the DOGMA agent, as a node).

The LLM only chooses a tool and its arguments. Explicit numbers in the text are parsed by
Python (`hints.py`) and override the model; profile facts fill gaps when the plan allows.
A small model that fails twice is escalated to the main model.
"""

from __future__ import annotations

import json
import logging
from decimal import Decimal
from typing import Any

from pydantic import ValidationError

from app.agents import prompts
from app.agents.deps import AgentDeps
from app.agents.hints import QueryHints, extract_hints
from app.agents.state import AgentState, merge_facts, plan_of
from app.config import LLMRole
from app.core import metrics
from app.exceptions import LLMInvalidResponseError
from app.llm.types import ChatRequest, ChatResult, Message, ToolCall
from app.schemas.search import RangeError
from app.tools import SEARCH_AGENT_TOOLS
from app.tools.search_args import REPLY_TOOL, SEARCH_TOOL, ReplyToolArguments, SearchToolArguments

logger = logging.getLogger(__name__)

MAX_REPAIR_ATTEMPTS = 1
PROFILE_FIELDS: dict[str, tuple[str, type]] = {
    "budget_max": ("max_price", int),
    "budget_min": ("min_price", int),
    "rooms": ("rooms", int),
    "preferred_city": ("city", str),
    "preferred_complex": ("complex_name", str),
    "min_area": ("min_area", float),
}


class InvalidToolCallError(Exception):
    """The model's tool call cannot be used; the reason is fed back once."""


def apply_hints(arguments: dict[str, Any], hints: QueryHints) -> dict[str, Any]:
    """Explicit values parsed from the text by Python win over the model's numbers."""
    merged = dict(arguments)
    overrides = hints.as_overrides()
    per_sqm_values = {
        v for k, v in overrides.items() if k in ("min_price_per_sqm", "max_price_per_sqm")
    }
    for name in ("min_price", "max_price"):
        # Models often put "метр не дороже 200 тысяч" into the apartment budget.
        if name not in overrides and merged.get(name) in per_sqm_values:
            logger.info("LLM budget dropped: the text gives a price per m²", extra={"field": name})
            merged.pop(name)
    for name, value in overrides.items():
        hint_value: object = float(value) if isinstance(value, Decimal) else value
        if merged.get(name) != hint_value:
            logger.info(
                "LLM value replaced by an explicit value from the text",
                extra={"field": name, "llm_value": merged.get(name), "text_value": hint_value},
            )
        merged[name] = hint_value
    return merged


def apply_profile(
    arguments: dict[str, Any], profile: dict[str, str]
) -> tuple[dict[str, Any], list[str]]:
    merged = dict(arguments)
    used: list[str] = []
    for key, (field, kind) in PROFILE_FIELDS.items():
        if key not in profile or merged.get(field) is not None:
            continue
        raw = profile[key]
        try:
            value: object = kind(float(raw)) if kind in (int, float) else raw
        except ValueError:
            continue
        merged[field] = value
        used.append(field)
    return merged, used


def _find_range_error(exc: ValidationError) -> RangeError | None:
    for error in exc.errors():
        ctx_error = (error.get("ctx") or {}).get("error")
        if isinstance(ctx_error, RangeError):
            return ctx_error
    return None


def _describe(exc: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(map(str, e['loc'])) or 'arguments'}: {e['msg']}" for e in exc.errors()
    )


def _profile_text(state: AgentState, use_profile: bool) -> str:
    profile = state.get("profile") or {}
    if not use_profile or not profile:
        return ""
    lines = ", ".join(f"{k}={v}" for k, v in profile.items())
    return f"Профиль пользователя из памяти (используй, только если в сообщении нет): {lines}"


async def search_agent(state: AgentState, deps: AgentDeps) -> dict[str, Any]:
    message = state["message"]
    plan = plan_of(state)
    hints = extract_hints(message)
    if hints.contradiction is not None:
        # An explicit inverted range needs no model at all.
        return {"search": {"status": "contradiction", "message": hints.contradiction}}

    skills = deps.workspace.select("search_agent", ["apartment-search", "clarification"])
    system = deps.workspace.system_prompt(
        prompts.SEARCH.format(
            complexes=", ".join(f"«{c}»" for c in state.get("complexes", [])) or "нет данных",
            cities=", ".join(state.get("cities", [])) or "нет данных",
            profile=_profile_text(state, plan.use_profile),
        ),
        skills=skills,
    )
    user_content = message
    if state.get("history"):
        user_content = f"История диалога:\n{state['history']}\n\nНовое сообщение: {message}"
    messages: list[Message] = [
        {"role": "system", "content": system},
        {"role": "user", "content": user_content},
    ]
    tools = deps.registry.specs(SEARCH_AGENT_TOOLS)
    roles: list[LLMRole] = ["fast", "main"] if plan.complexity == "simple" else ["main"]

    for index, role in enumerate(roles):
        if index > 0:
            metrics.LLM_ESCALATIONS.labels(from_role=roles[index - 1], to_role=role).inc()
            logger.info("search agent escalated", extra={"to_role": role})
        conversation = list(messages)
        for attempt in range(MAX_REPAIR_ATTEMPTS + 1):
            reply = await deps.router.chat(
                role, ChatRequest(messages=conversation, tools=tools, temperature=0)
            )
            call = reply.tool_calls[0] if reply.tool_calls else None
            try:
                return await _dispatch(state, deps, call, hints, plan.use_profile)
            except InvalidToolCallError as exc:
                metrics.LLM_INVALID_OUTPUT.labels(role=role, kind="tool_call").inc()
                logger.warning(
                    "invalid tool call",
                    extra={"role": role, "attempt": attempt + 1, "problem": str(exc)[:300]},
                )
                conversation = conversation + _repair_messages(reply, call, str(exc))
    raise LLMInvalidResponseError()


async def _dispatch(
    state: AgentState,
    deps: AgentDeps,
    call: ToolCall | None,
    hints: QueryHints,
    use_profile: bool,
) -> dict[str, Any]:
    if call is None:
        raise InvalidToolCallError(
            f"Нужно вызвать инструмент {SEARCH_TOOL} или {REPLY_TOOL}, а не отвечать текстом."
        )
    try:
        arguments = json.loads(call.arguments or "{}")
    except json.JSONDecodeError as exc:
        raise InvalidToolCallError("Аргументы инструмента должны быть корректным JSON.") from exc
    if not isinstance(arguments, dict):
        raise InvalidToolCallError("Аргументы инструмента должны быть JSON-объектом.")

    if call.name == REPLY_TOOL:
        try:
            reply = ReplyToolArguments.model_validate(arguments)
        except ValidationError as exc:
            raise InvalidToolCallError(_describe(exc)) from exc
        status = {
            "off_topic": "off_topic",
            "contradiction": "contradiction",
            "clarification_needed": "clarification",
        }[reply.reason]
        return {"search": {"status": status, "message": reply.message}}
    if call.name != SEARCH_TOOL:
        raise InvalidToolCallError(f"Неизвестный инструмент {call.name!r}.")

    merged = apply_hints(arguments, hints)
    profile_used: list[str] = []
    if use_profile:
        merged, profile_used = apply_profile(merged, state.get("profile") or {})
    try:
        SearchToolArguments.model_validate(merged).to_filters()
    except ValidationError as exc:
        range_error = _find_range_error(exc)
        if range_error is not None:
            return {
                "search": {
                    "status": "contradiction",
                    "message": f"Условия противоречат друг другу: {range_error}. "
                    "Уточните, пожалуйста, диапазон.",
                }
            }
        raise InvalidToolCallError(_describe(exc)) from exc

    result = await deps.registry.execute(SEARCH_TOOL, merged, deps.tool_context(state["user_id"]))
    if not result.ok:
        if "clarification" in result.data:
            return {
                "search": {
                    "status": "clarification",
                    "message": result.data["clarification"],
                    "candidates": result.data.get("candidates", []),
                }
            }
        raise InvalidToolCallError(result.content)
    payload = result.data
    return {
        "search": {
            "status": "ok" if payload["total_found"] else "no_results",
            "message": payload["message"],
            "filters": payload["applied_filters"],
            "total_found": payload["total_found"],
            "items": payload["items"],
            "notes": payload["notes"],
            "profile_used": profile_used,
        },
        "facts": merge_facts(state, result.facts),
    }


def _repair_messages(reply: ChatResult, call: ToolCall | None, problem: str) -> list[Message]:
    if call is None:
        return [
            {"role": "assistant", "content": reply.content or ""},
            {"role": "user", "content": f"Ошибка: {problem}"},
        ]
    return [
        {"role": "assistant", "content": "", "tool_calls": [call.as_payload()]},
        {
            "role": "tool",
            "content": f"Ошибка валидации аргументов: {problem} Исправь и вызови снова.",
            "tool_call_id": call.id,
            "name": call.name,
        },
    ]
