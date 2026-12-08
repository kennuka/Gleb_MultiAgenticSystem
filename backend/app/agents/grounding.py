"""Deterministic grounding check: every number and apartment reference in a draft must
come from the facts ledger (or from the user's own message).

This runs before the LLM validator: it is free, cannot hallucinate and catches the most
damaging error class — a made-up price, area or apartment.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from app.tools.base import Fact

_URL = re.compile(r"https?://\S+")
_DATE = re.compile(r"\b\d{1,2}[./]\d{1,2}[./]\d{2,4}\b|\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}:\d{2}\b")
_LIST_MARKER = re.compile(r"(?m)^\s*\d{1,2}[.)]\s")
_SQUARE = re.compile(r"(м|кв\.?\s*м)\s*(?:\^?2|²)", re.IGNORECASE)
_REF = re.compile(r"\[?#(\d{1,9})\]?")
_NUMBER = re.compile(
    r"(?<![\w.,])(?P<int>\d{1,3}(?:[   ]\d{3})+|\d+)(?:[.,](?P<frac>\d+))?"
    r"(?:\s*(?P<mult>млрд|млн|миллион\w*|миллиард\w*|тыс\w*|т\.\s?р\.?|к)(?![а-яё]))?"
    r"(?P<unit>\s*(?:₽|руб|р\.|%|процент|м²|лет|год))?",
    re.IGNORECASE,
)
_MULTIPLIERS = {
    "млрд": 10**9,
    "миллиард": 10**9,
    "млн": 10**6,
    "миллион": 10**6,
    "тыс": 10**3,
    "т.р": 10**3,
    "к": 10**3,
}
SMALL_NUMBER_LIMIT = 12
RELATIVE_TOLERANCE = Decimal("0.01")


@dataclass(frozen=True, slots=True)
class Mention:
    text: str
    value: Decimal
    tolerance: Decimal


@dataclass(slots=True)
class GroundingReport:
    numbers_checked: int = 0
    refs_checked: int = 0
    unsupported_numbers: list[str] = field(default_factory=list)
    unknown_refs: list[int] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.unsupported_numbers and not self.unknown_refs

    def issues(self) -> list[str]:
        issues = [
            f"Число «{text}» не подтверждается фактами — исправь по реестру фактов или убери."
            for text in self.unsupported_numbers
        ]
        issues += [
            f"Квартиры [#{ref}] нет среди найденных — не ссылайся на неё."
            for ref in self.unknown_refs
        ]
        return issues


def _multiplier(word: str | None) -> int:
    if not word:
        return 1
    lowered = word.lower().replace(" ", "")
    for prefix, value in _MULTIPLIERS.items():
        if lowered.startswith(prefix):
            return value
    return 1


def extract_mentions(text: str) -> list[Mention]:
    cleaned = _URL.sub(" ", text)
    cleaned = _REF.sub(" ", cleaned)
    cleaned = _DATE.sub(" ", cleaned)
    cleaned = _LIST_MARKER.sub(" ", cleaned)
    cleaned = _SQUARE.sub("м²", cleaned)
    mentions: list[Mention] = []
    for match in _NUMBER.finditer(cleaned):
        integer = re.sub(r"[   ]", "", match.group("int"))
        fraction = match.group("frac") or ""
        multiplier = _multiplier(match.group("mult"))
        try:
            base = Decimal(f"{integer}.{fraction}" if fraction else integer)
        except InvalidOperation:
            continue
        value = base * multiplier
        has_unit = bool(match.group("unit")) or multiplier > 1
        if value <= SMALL_NUMBER_LIMIT and not has_unit:
            continue  # counts, list positions, floors: too ambiguous to verify reliably
        precision = Decimal(1).scaleb(-len(fraction)) if fraction else Decimal(1)
        tolerance = precision * multiplier / 2
        mentions.append(Mention(text=match.group(0).strip(), value=value, tolerance=tolerance))
    return mentions


def referenced_ids(text: str) -> list[int]:
    return [int(ref) for ref in _REF.findall(_URL.sub(" ", text))]


def _supported(mention: Mention, numbers: list[Decimal]) -> bool:
    for known in numbers:
        allowed = min(mention.tolerance, abs(known) * RELATIVE_TOLERANCE)
        allowed = max(allowed, Decimal("0.5"))
        if abs(mention.value - known) <= allowed:
            return True
    return False


def user_numbers(message: str) -> list[Decimal]:
    """Numbers the user said, with shared units («от 10 до 5 млн» → 10 млн and 5 млн)."""
    values: list[Decimal] = []
    for match in _NUMBER.finditer(_URL.sub(" ", message)):
        integer = re.sub(r"[ \u00a0\u202f]", "", match.group("int"))
        fraction = match.group("frac")
        try:
            base = Decimal(f"{integer}.{fraction}" if fraction else integer)
        except InvalidOperation:
            continue
        values += [base, base * 1000, base * 1_000_000]
    return values


def check_grounding(draft: str, facts: list[Fact], user_message: str) -> GroundingReport:
    numbers = [Decimal(str(f.number)) for f in facts if f.number is not None]
    numbers += user_numbers(user_message)
    apartment_ids = {
        int(f.key.split(":", 1)[1].split(".", 1)[0])
        for f in facts
        if f.key.startswith("apartment:")
    }
    report = GroundingReport()
    for mention in extract_mentions(draft):
        report.numbers_checked += 1
        if not _supported(mention, numbers) and mention.text not in report.unsupported_numbers:
            report.unsupported_numbers.append(mention.text)
    for ref in referenced_ids(draft):
        report.refs_checked += 1
        if ref not in apartment_ids and ref not in report.unknown_refs:
            report.unknown_refs.append(ref)
    return report
