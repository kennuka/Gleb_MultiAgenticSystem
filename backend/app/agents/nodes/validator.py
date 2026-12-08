"""validator: deterministic grounding check, then an LLM of another model family."""

from __future__ import annotations

import logging
from typing import Any

from app.agents import prompts
from app.agents.deps import AgentDeps
from app.agents.grounding import check_grounding
from app.agents.nodes.writer import render_facts
from app.agents.state import AgentState, Verdict, facts_of
from app.core import metrics
from app.llm.router import StructuredOutputError
from app.llm.types import Message

logger = logging.getLogger(__name__)


async def validator(state: AgentState, deps: AgentDeps) -> dict[str, Any]:
    draft = state.get("draft", "")
    facts = facts_of(state)
    report = check_grounding(draft, facts, state["message"])
    for _ in report.unsupported_numbers:
        metrics.GROUNDING_VIOLATIONS.labels(kind="number").inc()
    for _ in report.unknown_refs:
        metrics.GROUNDING_VIOLATIONS.labels(kind="apartment_ref").inc()
    grounding = {
        "numbers_checked": report.numbers_checked,
        "refs_checked": report.refs_checked,
        "unsupported_numbers": report.unsupported_numbers,
        "unknown_refs": report.unknown_refs,
    }
    if not draft.strip():
        verdict = Verdict(verdict="revise", issues=["Ответ пустой."], score=1)
        return _result(verdict, "grounding", grounding)
    if not report.ok:
        verdict = Verdict(verdict="revise", issues=report.issues(), score=1)
        return _result(verdict, "grounding", grounding)

    skills = deps.workspace.select("validator", ["answer-validation"])
    system = deps.workspace.system_prompt(prompts.VALIDATOR, skills=skills)
    content = "\n\n".join(
        [
            f"Запрос пользователя: {state['message']}",
            f"Итог поиска: {(state.get('search') or {}).get('message', 'поиск не выполнялся')}",
            "Реестр фактов:\n" + render_facts(facts),
            "Черновик ответа:\n" + draft,
        ]
    )
    messages: list[Message] = [
        {"role": "system", "content": system},
        {"role": "user", "content": content},
    ]
    try:
        verdict, _ = await deps.router.structured("validator", messages, Verdict)
        source = "llm"
    except StructuredOutputError:
        # Numbers are already verified; an unusable verdict must not block the answer.
        logger.warning("validator returned no usable verdict, relying on the grounding check")
        verdict = Verdict(verdict="approve", issues=[], score=3)
        source = "grounding_only"
    if verdict.verdict == "revise" and not verdict.issues:
        verdict = verdict.model_copy(update={"verdict": "approve"})
    return _result(verdict, source, grounding)


def _result(verdict: Verdict, source: str, grounding: dict[str, Any]) -> dict[str, Any]:
    metrics.VALIDATOR_VERDICTS.labels(verdict=verdict.verdict, source=source).inc()
    return {
        "verdict": {**verdict.model_dump(), "source": source, "grounding": grounding},
        "feedback": verdict.issues if verdict.verdict == "revise" else [],
    }
