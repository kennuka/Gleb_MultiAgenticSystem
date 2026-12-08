"""Domain exceptions. The API layer maps them to HTTP responses with a uniform error body."""

from __future__ import annotations

from typing import Any, ClassVar


class AppError(Exception):
    """Base class for expected, user-facing errors."""

    status_code: int = 500
    code: str = "internal_error"

    def __init__(self, message: str, *, details: Any = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details


class FilterValueNotResolvedError(AppError):
    """A residential complex or city named by the user is unknown or ambiguous."""

    status_code = 422
    code = "filter_value_not_resolved"

    _LABELS: ClassVar[dict[str, str]] = {"complex_name": "ЖК", "city": "Город"}

    def __init__(
        self, field: str, query: str, candidates: list[str], *, ambiguous: bool = True
    ) -> None:
        self.field = field
        self.query = query
        self.candidates = candidates
        self.ambiguous = ambiguous
        label = self._LABELS.get(field, field)
        if ambiguous and candidates:
            message = (
                f"{label} «{query}» не найден однозначно. Уточните, что вы имели в виду: "
                f"{', '.join(candidates)}."
            )
        elif candidates:
            message = f"{label} «{query}» в базе нет. Доступные варианты: {', '.join(candidates)}."
        else:
            message = f"{label} «{query}» в базе нет."
        super().__init__(
            message,
            details={
                "field": field,
                "query": query,
                "reason": "ambiguous" if ambiguous else "not_found",
                "candidates": candidates,
            },
        )


class LLMUnavailableError(AppError):
    status_code = 503
    code = "llm_unavailable"

    def __init__(
        self, message: str = "LLM-провайдер временно недоступен. Повторите позже."
    ) -> None:
        super().__init__(message)


class LLMRateLimitedError(AppError):
    status_code = 503
    code = "llm_rate_limited"

    def __init__(self) -> None:
        super().__init__("Превышен лимит запросов к LLM-провайдеру. Повторите позже.")


class LLMInvalidResponseError(AppError):
    status_code = 502
    code = "llm_invalid_response"

    def __init__(self) -> None:
        super().__init__(
            "Не удалось разобрать запрос: модель вернула некорректный ответ. "
            "Попробуйте переформулировать."
        )


class UnauthorizedError(AppError):
    status_code = 401
    code = "unauthorized"

    def __init__(self, message: str = "Требуется вход в систему") -> None:
        super().__init__(message)


class NotFoundError(AppError):
    status_code = 404
    code = "not_found"

    def __init__(self, what: str) -> None:
        super().__init__(f"{what} не найден(а)")


class ConflictError(AppError):
    status_code = 409

    def __init__(self, code: str, message: str, *, details: Any = None) -> None:
        self.code = code
        super().__init__(message, details=details)


class SourceError(Exception):
    """Unrecoverable problem talking to the data source (after retries)."""


class SourceFormatError(SourceError):
    """The data source returned a payload with an unexpected structure."""
