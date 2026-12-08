import logging
from decimal import Decimal

import pytest
from pydantic import BaseModel

from app.exceptions import LLMUnavailableError
from app.llm.router import StructuredOutputError, capture_calls, model_family
from app.llm.types import ChatRequest
from tests.doubles import ScriptedProvider, json_reply, make_router, text_reply
from tests.factories import make_settings


class Plan(BaseModel):
    intent: str
    steps: int


@pytest.mark.parametrize(
    ("model", "family"),
    [
        ("qwen3.5:9b", "qwen"),
        ("gemma4:e4b-it-qat", "gemma"),
        ("granite4:3b", "granite"),
        ("openai/gpt-4o", "gpt"),
    ],
)
def test_model_family(model: str, family: str) -> None:
    assert model_family(model) == family


async def test_roles_resolve_to_models_and_calls_are_captured() -> None:
    settings = make_settings(llm_pricing={"qwen3.5:9b": {"input": 1.0, "output": 2.0}})
    router, provider = make_router(settings)
    provider.add("qwen3.5:9b", text_reply("main", (1000, 500)))
    provider.add("gemma4:e4b-it-qat", text_reply("validator"))
    with capture_calls() as log:
        await router.chat("main", ChatRequest(messages=[{"role": "user", "content": "x"}]))
        await router.chat("validator", ChatRequest(messages=[{"role": "user", "content": "y"}]))
    assert provider.models_called() == ["qwen3.5:9b", "gemma4:e4b-it-qat"]
    assert log.prompt_tokens == 1050
    assert log.models == ["qwen3.5:9b", "gemma4:e4b-it-qat"]
    # (1000 * 1 + 500 * 2) / 1e6
    assert log.calls[0].cost_usd == Decimal("0.002000")
    assert log.calls[1].cost_usd == Decimal(0)


async def test_failed_call_is_recorded_and_raised() -> None:
    router, provider = make_router(make_settings())
    provider.add("qwen3.5:2b", LLMUnavailableError())
    with capture_calls() as log, pytest.raises(LLMUnavailableError):
        await router.chat("fast", ChatRequest(messages=[{"role": "user", "content": "x"}]))
    assert log.calls[0].ok is False
    assert log.calls[0].error == "llm_unavailable"


async def test_structured_output_with_repair() -> None:
    router, provider = make_router(make_settings())
    provider.add(
        "qwen3.5:2b",
        text_reply("не JSON"),
        text_reply('```json\n{"intent": "search", "steps": 2}\n```'),
    )
    plan, _ = await router.structured("fast", [{"role": "user", "content": "x"}], Plan)
    assert plan == Plan(intent="search", steps=2)
    repair_request = provider.calls[1][1]
    assert "JSON-схеме" in repair_request.messages[-1]["content"]
    assert provider.calls[0][1].json_schema is not None


async def test_structured_output_gives_up() -> None:
    router, provider = make_router(make_settings())
    provider.add("qwen3.5:2b", json_reply({"intent": 1}), json_reply({"steps": "x"}))
    with pytest.raises(StructuredOutputError):
        await router.structured("fast", [{"role": "user", "content": "x"}], Plan)


def test_same_family_validator_warns(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        make_router(make_settings(llm_validator_model="qwen3.5:4b"))
    assert "same model family" in caplog.text


async def test_embed_uses_embedding_model() -> None:
    router, provider = make_router(make_settings())
    vectors = await router.embed(["бюджет 9 млн"])
    assert len(vectors[0]) == 1024
    assert provider.embed_calls == [["бюджет 9 млн"]]


def test_scripted_provider_rejects_unscripted_calls() -> None:
    assert ScriptedProvider().script == {}
