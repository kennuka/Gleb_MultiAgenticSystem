"""memory: choose the final answer, then update L2 (facts, episode) and fold L1."""

from __future__ import annotations

import logging
import uuid
from typing import Any

from pydantic import BaseModel, Field

from app.agents import prompts
from app.agents.deps import AgentDeps
from app.agents.nodes.writer import strip_reasoning
from app.agents.state import AgentState
from app.exceptions import AppError
from app.llm.types import ChatRequest, Message
from app.memory.long_term import FACT_KEYS, ExtractedFact

logger = logging.getLogger(__name__)


class MemoryExtraction(BaseModel):
    facts: list[ExtractedFact] = Field(default_factory=list, max_length=8)
    episode_summary: str = Field(min_length=3, max_length=300)


def final_answer(state: AgentState) -> dict[str, Any]:
    if state.get("answer"):
        return {
            "answer": state["answer"],
            "answer_source": state.get("answer_source", "fallback"),
            "needs_input": False,
        }
    search = state.get("search") or {}
    status = search.get("status")
    if status in ("clarification", "contradiction"):
        text = search.get("message", "Уточните, пожалуйста, запрос.")
        candidates = search.get("candidates") or []
        if candidates and not all(c in text for c in candidates):
            text += " Варианты: " + ", ".join(candidates) + "."
        return {"answer": text, "answer_source": "clarification", "needs_input": True}
    if status == "off_topic" or (state.get("plan") or {}).get("intent") == "off_topic":
        return {
            "answer": prompts.OFF_TOPIC_ANSWER,
            "answer_source": "template",
            "needs_input": False,
        }
    return {"answer": state.get("draft", ""), "answer_source": "writer", "needs_input": False}


async def memory(state: AgentState, deps: AgentDeps) -> dict[str, Any]:
    result = final_answer(state)
    report: dict[str, Any] = {}
    user_id = uuid.UUID(state["user_id"])
    run_id = uuid.UUID(state["run_id"])
    session_id = uuid.UUID(state["session_id"])

    skills = deps.workspace.select("memory", ["memory-extraction"])
    system = deps.workspace.system_prompt(
        prompts.MEMORY.format(keys=", ".join(FACT_KEYS)), skills=skills
    )
    messages: list[Message] = [
        {"role": "system", "content": system},
        {
            "role": "user",
            "content": f"Сообщение пользователя: {state['message']}\n\n"
            f"Ответ ассистента: {result['answer'][:1500]}\n\n"
            f"Уже известно: {state.get('profile') or 'ничего'}",
        },
    ]
    try:
        extraction, _ = await deps.router.structured("fast", messages, MemoryExtraction)
        written = await deps.long_term.upsert_facts(user_id, run_id, extraction.facts)
        await deps.long_term.add_episode(user_id, session_id, run_id, extraction.episode_summary)
        report = {
            "facts_created": written.created,
            "facts_superseded": written.superseded,
            "facts_unchanged": written.unchanged,
            "facts_skipped": written.skipped,
            "episode": extraction.episode_summary,
        }
    except AppError as exc:
        logger.warning("long-term memory update skipped", extra={"reason": exc.code})
        report = {"skipped": exc.code}

    try:
        report["summary_folded"] = await _fold_history(deps, session_id)
    except AppError as exc:
        logger.warning("session summary skipped", extra={"reason": exc.code})
    return {**result, "memory_report": report}


async def _fold_history(deps: AgentDeps, session_id: uuid.UUID) -> int:
    previous, rows = await deps.short_term.turns_to_fold(session_id)
    if not rows:
        return 0
    skills = deps.workspace.select("memory", ["session-summary"])
    transcript = "\n".join(
        f"{'Пользователь' if m.role == 'user' else 'Ассистент'}: {m.content[:800]}" for m in rows
    )
    messages: list[Message] = [
        {"role": "system", "content": deps.workspace.system_prompt(prompts.SUMMARY, skills=skills)},
        {
            "role": "user",
            "content": f"Предыдущее краткое содержание: {previous or 'нет'}\n\n"
            f"Реплики:\n{transcript}",
        },
    ]
    reply = await deps.router.chat("fast", ChatRequest(messages=messages, max_tokens=400))
    summary = strip_reasoning(reply.content)
    if summary:
        await deps.short_term.set_summary(session_id, summary[:2000], rows[-1].id)
    return len(rows)
