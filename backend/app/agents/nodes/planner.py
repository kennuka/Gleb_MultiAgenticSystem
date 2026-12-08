"""planner: intent, complexity, which agents and skills are needed (fast model, JSON)."""

from __future__ import annotations

import logging
from typing import Any

from app.agents import prompts
from app.agents.deps import AgentDeps
from app.agents.hints import extract_hints
from app.agents.state import AgentState, Plan
from app.core import metrics
from app.llm.router import StructuredOutputError
from app.llm.types import Message

logger = logging.getLogger(__name__)

ANALYSIS_INTENTS = {"mortgage", "compare", "market", "complex_info"}
INTENT_SKILLS = {
    "search": ["apartment-search", "clarification"],
    "mortgage": ["mortgage-calculation", "apartment-search"],
    "compare": ["apartment-comparison"],
    "market": ["market-analysis"],
    "complex_info": ["market-analysis"],
}


def normalize_plan(plan: Plan, message: str, known_skills: set[str]) -> Plan:
    """Make the plan internally consistent; the model's JSON is advice, not law."""
    hints = extract_hints(message)
    intent = plan.intent
    if intent in ("smalltalk", "off_topic") and (hints.as_overrides() or hints.contradiction):
        intent = "search"  # explicit prices/rooms/areas mean the user is searching
    needs_search = plan.needs_search or intent == "search"
    needs_analysis = plan.needs_analysis or intent in ANALYSIS_INTENTS
    if intent in ("market", "complex_info"):
        needs_search = plan.needs_search and bool(hints.as_overrides())
    if intent in ("smalltalk", "off_topic"):
        needs_search = needs_analysis = False
    skills = [s for s in plan.skills if s in known_skills]
    for skill in INTENT_SKILLS.get(intent, []):
        if skill not in skills:
            skills.append(skill)
    return plan.model_copy(
        update={
            "intent": intent,
            "needs_search": needs_search,
            "needs_analysis": needs_analysis,
            "skills": skills,
        }
    )


async def planner(state: AgentState, deps: AgentDeps) -> dict[str, Any]:
    workspace = deps.workspace
    system = workspace.system_prompt(prompts.PLANNER.format(skills=workspace.catalog()))
    context = [f"Сообщение пользователя: {state['message']}"]
    if state.get("history"):
        context.insert(0, f"История диалога:\n{state['history']}")
    if state.get("memory"):
        context.insert(0, state["memory"])
    messages: list[Message] = [
        {"role": "system", "content": system},
        {"role": "user", "content": "\n\n".join(context)},
    ]
    try:
        plan, _ = await deps.router.structured("fast", messages, Plan)
    except StructuredOutputError:
        logger.warning("planner failed to produce a plan, using the default search plan")
        plan = Plan(
            intent="search",
            needs_search=True,
            needs_analysis=False,
            complexity="complex",
            use_profile=False,
            reasoning="план по умолчанию: модель не вернула корректный JSON",
        )
    plan = normalize_plan(plan, state["message"], set(workspace.skills))
    metrics.INTENTS.labels(intent=plan.intent, complexity=plan.complexity).inc()
    return {"plan": plan.model_dump()}
