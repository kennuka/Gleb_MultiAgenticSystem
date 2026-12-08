"""analyst: ReAct loop over calculation tools (market stats, mortgage, comparison, sandbox)."""

from __future__ import annotations

import json
import logging
from typing import Any

from app.agents import prompts
from app.agents.deps import AgentDeps
from app.agents.state import AgentState, merge_facts, plan_of
from app.llm.types import ChatRequest, Message
from app.tools import ANALYST_TOOLS
from app.tools.base import Fact

logger = logging.getLogger(__name__)

MAX_SANDBOX_CALLS = 3
_OBSERVATION_LIMIT = 3000


def _context(state: AgentState, include_profile: bool) -> str:
    parts: list[str] = []
    if state.get("history"):
        parts.append(f"История диалога:\n{state['history']}")
    search = state.get("search") or {}
    if search.get("items"):
        brief = [
            {k: item[k] for k in ("id", "complex", "type", "area_m2", "floor", "price_rub")}
            for item in search["items"]
        ]
        parts.append(
            "Найденные квартиры (используй их id): " + json.dumps(brief, ensure_ascii=False)
        )
    profile = state.get("profile") or {}
    if include_profile and profile:
        parts.append("Профиль пользователя: " + ", ".join(f"{k}={v}" for k, v in profile.items()))
    parts.append(f"Запрос пользователя: {state['message']}")
    return "\n\n".join(parts)


async def analyst(state: AgentState, deps: AgentDeps) -> dict[str, Any]:
    plan = plan_of(state)
    skills = deps.workspace.select("analyst", plan.skills)
    profile_relevant = plan.use_profile or plan.intent == "mortgage"
    system = deps.workspace.system_prompt(
        prompts.ANALYST.format(
            max_steps=deps.settings.analyst_max_steps,
            profile="Значения из профиля можно передавать в mortgage_calc, если пользователь "
            "не назвал свои."
            if profile_relevant
            else "",
        ),
        skills=skills,
    )
    messages: list[Message] = [
        {"role": "system", "content": system},
        {"role": "user", "content": _context(state, profile_relevant)},
    ]
    tools = deps.registry.specs(ANALYST_TOOLS)
    ctx = deps.tool_context(state["user_id"])
    analysis = list(state.get("analysis", []))
    new_facts: list[Fact] = []
    sandbox_calls = 0

    for step in range(deps.settings.analyst_max_steps):
        reply = await deps.router.chat("main", ChatRequest(messages=list(messages), tools=tools))
        if not reply.tool_calls:
            if reply.content.strip():
                analysis.append({"step": step + 1, "note": reply.content.strip()[:500]})
            break
        messages.append(
            {
                "role": "assistant",
                "content": reply.content,
                "tool_calls": [call.as_payload() for call in reply.tool_calls],
            }
        )
        for call in reply.tool_calls:
            if call.name == "run_python":
                sandbox_calls += 1
            if call.name == "run_python" and sandbox_calls > MAX_SANDBOX_CALLS:
                content, ok = "Лимит вызовов run_python исчерпан.", False
            else:
                result = await deps.registry.execute(call.name, call.arguments, ctx)
                content, ok = result.content, result.ok
                new_facts.extend(result.facts)
            analysis.append(
                {
                    "step": step + 1,
                    "tool": call.name,
                    "arguments": call.arguments[:1000],
                    "ok": ok,
                    "observation": content[:_OBSERVATION_LIMIT],
                }
            )
            messages.append(
                {
                    "role": "tool",
                    "content": content[:_OBSERVATION_LIMIT],
                    "tool_call_id": call.id,
                    "name": call.name,
                }
            )
    else:
        logger.info(
            "analyst stopped at the step limit", extra={"steps": deps.settings.analyst_max_steps}
        )
    return {"analysis": analysis, "facts": merge_facts(state, new_facts)}
