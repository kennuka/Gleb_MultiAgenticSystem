import json

import httpx
import openai
import pytest

from app.exceptions import LLMRateLimitedError, LLMUnavailableError
from app.llm.openai_compat import OpenAICompatibleProvider
from app.llm.types import ChatRequest, ToolSpec


def make(handler: httpx.MockTransport) -> OpenAICompatibleProvider:
    client = openai.AsyncOpenAI(
        api_key="k",
        base_url="http://api.test/v1",
        http_client=httpx.AsyncClient(transport=handler),
        max_retries=0,
    )
    return OpenAICompatibleProvider(base_url="", api_key="", timeout=5, client=client)


async def test_chat_with_tools_and_usage() -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "id": "x",
                "object": "chat.completion",
                "created": 0,
                "model": "gpt-test",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "c1",
                                    "type": "function",
                                    "function": {"name": "t", "arguments": "{}"},
                                }
                            ],
                        },
                    }
                ],
                "usage": {"prompt_tokens": 11, "completion_tokens": 3, "total_tokens": 14},
            },
        )

    provider = make(httpx.MockTransport(handler))
    result = await provider.chat(
        "gpt-test",
        ChatRequest(
            messages=[{"role": "user", "content": "hi"}],
            tools=[ToolSpec("t", "d", {"type": "object", "properties": {}})],
            json_schema=None,
        ),
    )
    assert result.tool_calls[0].name == "t"
    assert result.usage.total_tokens == 14
    assert seen["model"] == "gpt-test"


@pytest.mark.parametrize(
    ("status", "error"),
    [(429, LLMRateLimitedError), (500, LLMUnavailableError), (401, LLMUnavailableError)],
)
async def test_errors(status: int, error: type[Exception]) -> None:
    provider = make(
        httpx.MockTransport(lambda r: httpx.Response(status, json={"error": {"message": "x"}}))
    )
    with pytest.raises(error):
        await provider.chat("m", ChatRequest(messages=[{"role": "user", "content": "x"}]))
