import json

import httpx
import pytest
import respx

from app.exceptions import LLMInvalidResponseError, LLMRateLimitedError, LLMUnavailableError
from app.llm.ollama import OllamaProvider
from app.llm.types import ChatRequest, Message, ToolSpec

BASE = "http://ollama.test"


def provider() -> OllamaProvider:
    return OllamaProvider(BASE, timeout=5, num_ctx=4096, keep_alive="5m")


def ok_body(**message: object) -> dict[str, object]:
    return {
        "model": "qwen3.5:9b",
        "message": {"role": "assistant", "content": "", **message},
        "prompt_eval_count": 120,
        "eval_count": 15,
    }


@respx.mock
async def test_chat_maps_tool_calls_usage_and_options() -> None:
    route = respx.post(f"{BASE}/api/chat").mock(
        return_value=httpx.Response(
            200,
            json=ok_body(
                tool_calls=[{"function": {"name": "search_apartments", "arguments": {"rooms": 0}}}]
            ),
        )
    )
    tool = ToolSpec("search_apartments", "d", {"type": "object", "properties": {}})
    history: list[Message] = [
        {"role": "user", "content": "студия"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "c1", "name": "search_apartments", "arguments": '{"rooms": 1}'}],
        },
        {"role": "tool", "content": "{}", "tool_call_id": "c1", "name": "search_apartments"},
    ]
    result = await provider().chat("qwen3.5:9b", ChatRequest(messages=history, tools=[tool]))

    sent = json.loads(route.calls.last.request.content)
    assert sent["think"] is False
    assert sent["stream"] is False
    assert sent["options"]["num_ctx"] == 4096
    assert sent["tools"][0]["function"]["name"] == "search_apartments"
    assert sent["messages"][1]["tool_calls"][0]["function"]["arguments"] == {"rooms": 1}
    assert sent["messages"][2]["tool_name"] == "search_apartments"
    assert result.tool_calls[0].name == "search_apartments"
    assert json.loads(result.tool_calls[0].arguments) == {"rooms": 0}
    assert (result.usage.prompt_tokens, result.usage.completion_tokens) == (120, 15)


@respx.mock
async def test_model_without_thinking_is_retried_without_flag() -> None:
    route = respx.post(f"{BASE}/api/chat").mock(
        side_effect=[
            httpx.Response(400, json={"error": "gemma does not support thinking"}),
            httpx.Response(200, json=ok_body(content="ok")),
            httpx.Response(200, json=ok_body(content="again")),
        ]
    )
    p = provider()
    request = ChatRequest(
        messages=[{"role": "user", "content": "hi"}], json_schema={"type": "object"}
    )
    assert (await p.chat("gemma", request)).content == "ok"
    assert (await p.chat("gemma", request)).content == "again"
    bodies = [json.loads(call.request.content) for call in route.calls]
    assert "think" in bodies[0]
    assert "think" not in bodies[1] and "think" not in bodies[2]
    assert bodies[1]["format"] == {"type": "object"}


@respx.mock
@pytest.mark.parametrize(
    ("response", "error"),
    [
        (httpx.Response(429), LLMRateLimitedError),
        (httpx.Response(503), LLMUnavailableError),
        (httpx.Response(404, text="model not found"), LLMUnavailableError),
        (httpx.Response(200, text="not json"), LLMInvalidResponseError),
        (httpx.Response(200, json={"no": "message"}), LLMInvalidResponseError),
    ],
)
async def test_error_mapping(response: httpx.Response, error: type[Exception]) -> None:
    respx.post(f"{BASE}/api/chat").mock(return_value=response)
    with pytest.raises(error):
        await provider().chat("m", ChatRequest(messages=[{"role": "user", "content": "x"}]))


@respx.mock
async def test_connection_error_is_unavailable() -> None:
    respx.post(f"{BASE}/api/chat").mock(side_effect=httpx.ConnectError("refused"))
    with pytest.raises(LLMUnavailableError):
        await provider().chat("m", ChatRequest(messages=[{"role": "user", "content": "x"}]))


@respx.mock
async def test_embed() -> None:
    respx.post(f"{BASE}/api/embed").mock(
        return_value=httpx.Response(200, json={"embeddings": [[0.1, 0.2], [0.3, 0.4]]})
    )
    assert await provider().embed("bge-m3", ["a", "b"]) == [[0.1, 0.2], [0.3, 0.4]]


@respx.mock
async def test_embed_count_mismatch() -> None:
    respx.post(f"{BASE}/api/embed").mock(
        return_value=httpx.Response(200, json={"embeddings": [[1.0]]})
    )
    with pytest.raises(LLMInvalidResponseError):
        await provider().embed("bge-m3", ["a", "b"])
