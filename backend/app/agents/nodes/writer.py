"""writer (LLM) and fallback (template) — the two ways an answer is produced."""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Any

from app.agents import prompts
from app.agents.deps import AgentDeps
from app.agents.state import AgentState, facts_of, plan_of
from app.core import metrics
from app.llm.types import ChatRequest, Message
from app.tools.base import Fact

_THINK = re.compile(r"<think>.*?</think>", re.DOTALL)
_UNITS = {"RUB": "₽", "m2": "м²", "RUB/m2": "₽/м²", "%": "%", "years": "лет", "pcs": "шт."}
_APARTMENT_ORDER = (
    "complex",
    "city",
    "rooms",
    "area",
    "floor",
    "price",
    "old_price",
    "price_per_sqm",
    "completion",
    "url",
)
_APARTMENT_LABELS = {
    "complex": "ЖК",
    "city": "город",
    "rooms": "комнат (0 — студия)",
    "area": "площадь",
    "floor": "этаж",
    "price": "цена",
    "old_price": "цена до скидки",
    "price_per_sqm": "цена м²",
    "completion": "срок сдачи",
    "url": "ссылка",
}


def format_number(value: float) -> str:
    if float(value).is_integer():
        return f"{int(value):,}".replace(",", " ")
    return f"{value:,.2f}".replace(",", " ").replace(".", ",").rstrip("0").rstrip(",")


def format_fact_value(fact: Fact) -> str:
    if fact.number is None:
        return fact.text or ""
    unit = _UNITS.get(fact.unit or "", "")
    return f"{format_number(fact.number)} {unit}".strip()


def render_facts(facts: list[Fact]) -> str:
    apartments: dict[str, dict[str, Fact]] = defaultdict(dict)
    others: list[Fact] = []
    for fact in facts:
        if fact.key.startswith("apartment:"):
            head, _, attribute = fact.key.partition(".")
            apartments[head.split(":", 1)[1]][attribute] = fact
        else:
            others.append(fact)
    lines: list[str] = []
    for apartment_id, attributes in apartments.items():
        parts = [
            f"{_APARTMENT_LABELS[name]} {format_fact_value(attributes[name])}"
            for name in _APARTMENT_ORDER
            if name in attributes
        ]
        lines.append(f"Квартира [#{apartment_id}]: " + "; ".join(parts))
    lines.extend(f"- {fact.label}: {format_fact_value(fact)}" for fact in others)
    return "\n".join(lines) or "(фактов нет)"


def strip_reasoning(text: str) -> str:
    return _THINK.sub("", text).strip()


async def writer(state: AgentState, deps: AgentDeps) -> dict[str, Any]:
    plan = plan_of(state)
    skill_names = ["answer-writing", *plan.skills]
    skills = deps.workspace.select("writer", skill_names)
    system = deps.workspace.system_prompt(prompts.WRITER, skills=skills)
    sections = [f"Запрос пользователя: {state['message']}"]
    if plan.intent in ("smalltalk", "off_topic"):
        sections.append(prompts.SMALLTALK_HINT)
    if state.get("history"):
        sections.insert(0, f"История диалога:\n{state['history']}")
    search = state.get("search") or {}
    if search:
        notes = [search.get("message", ""), *search.get("notes", [])]
        if search.get("profile_used"):
            notes.append(
                "Из профиля пользователя подставлены: " + ", ".join(search["profile_used"])
            )
        sections.append("Итог поиска: " + " ".join(n for n in notes if n))
    analysis = [entry for entry in state.get("analysis", []) if not entry.get("ok", True)]
    if analysis:
        failed = "; ".join(f"{a['tool']}: {a['observation'][:200]}" for a in analysis)
        sections.append(f"Неудачные расчёты (сообщи, что посчитать не удалось): {failed}")
    freshness = state.get("freshness") or {}
    if freshness.get("last_synced_at"):
        sections.append(f"Данные каталога обновлены: {freshness['last_synced_at'][:10]}")
    sections.append("Реестр фактов:\n" + render_facts(facts_of(state)))
    feedback = state.get("feedback") or []
    revisions = state.get("revisions", 0)
    if feedback and state.get("draft"):
        sections.append(
            "Предыдущий черновик:\n" + state["draft"] + "\n\nЗамечания проверяющего — исправь "
            "именно их:\n" + "\n".join(f"- {issue}" for issue in feedback)
        )
        revisions += 1
    messages: list[Message] = [
        {"role": "system", "content": system},
        {"role": "user", "content": "\n\n".join(sections)},
    ]
    reply = await deps.router.chat(
        "main", ChatRequest(messages=messages, temperature=deps.settings.llm_temperature)
    )
    return {"draft": strip_reasoning(reply.content), "revisions": revisions}


def build_fallback_answer(state: AgentState) -> str:
    """Deterministic answer from the facts ledger: always grounded, never pretty."""
    search = state.get("search") or {}
    lines: list[str] = []
    if search.get("message"):
        lines.append(search["message"])
    for item in search.get("items", []):
        line = (
            f"- [#{item['id']}] {item['complex']}, {item['type']}, "
            f"{format_number(item['area_m2'])} м², этаж {item['floor']}, "
            f"{format_number(item['price_rub'])} ₽ — {item.get('explanation', '')} {item['url']}"
        )
        lines.append(line.rstrip())
    other = [
        f for f in facts_of(state) if not f.key.startswith(("apartment:", "search.", "filter."))
    ]
    if other:
        lines.append("Расчёты:")
        lines.extend(f"- {fact.label}: {format_fact_value(fact)}" for fact in other)
    if not lines:
        lines.append(
            "Не удалось подготовить проверенный ответ на этот запрос. Попробуйте "
            "переформулировать или уточнить параметры."
        )
    return "\n".join(lines)


async def fallback(state: AgentState, deps: AgentDeps) -> dict[str, Any]:
    metrics.FALLBACK_ANSWERS.inc()
    return {"answer": build_fallback_answer(state), "answer_source": "fallback"}
