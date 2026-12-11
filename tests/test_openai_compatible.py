import json
from typing import Any

import httpx2
import pytest
from openai import AsyncOpenAI

from coding_agent import openai_compatible
from coding_agent.agent import ToolCall
from coding_agent.openai_compatible import ModelProviderError, OpenAICompatibleClient

pytestmark = pytest.mark.asyncio

BASE_URL = "https://models.example.test/custom/v1"
API_KEY = "test-provider-key"
MODEL = "vendor/arbitrary-model"


def _event(delta: dict[str, Any], finish_reason: str | None = None) -> bytes:
    chunk = {
        "id": "chatcmpl-test",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": MODEL,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
    }
    return f"data: {json.dumps(chunk)}\n\n".encode()


def _events(*chunks: bytes) -> httpx2.Response:
    return httpx2.Response(
        200,
        headers={"Content-Type": "text/event-stream"},
        content=b"".join((*chunks, b"data: [DONE]\n\n")),
    )


async def test_streamed_tool_turn_round_trips_model_extensions(monkeypatch):
    monkeypatch.setenv("OPENAI_ORG_ID", "openai-org")
    monkeypatch.setenv("OPENAI_PROJECT_ID", "openai-project")
    requests: list[dict[str, Any]] = []
    tools = [{"type": "function", "function": {"name": "read_file"}}]
    signature = {"google": {"thought_signature": "opaque-signature"}}

    def handle(request: httpx2.Request) -> httpx2.Response:
        assert str(request.url) == f"{BASE_URL}/chat/completions"
        assert request.headers["Authorization"] == f"Bearer {API_KEY}"
        assert "OpenAI-Organization" not in request.headers
        assert "OpenAI-Project" not in request.headers
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            return _events(
                _event(
                    {
                        "role": "assistant",
                        "content": "Reading.",
                        "reasoning_details": [
                            {"type": "reasoning.text", "index": 0, "text": "Use "}
                        ],
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call-1",
                                "type": "function",
                                "function": {
                                    "name": "read_file",
                                    "arguments": '{"path":"',
                                },
                                "extra_content": signature,
                            }
                        ],
                    }
                ),
                _event(
                    {
                        "reasoning_details": [
                            {
                                "type": "reasoning.text",
                                "index": 0,
                                "text": "a tool.",
                                "signature": "reasoning-signature",
                            }
                        ],
                        "tool_calls": [
                            {
                                "index": 0,
                                "type": "function",
                                "function": {"arguments": 'README.md"}'},
                            }
                        ],
                    }
                ),
                _event({}, finish_reason="stop"),
            )
        return _events(_event({"content": "Done."}, finish_reason="stop"))

    async with AsyncOpenAI(
        api_key=API_KEY,
        base_url=BASE_URL,
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handle)),
    ) as sdk:
        model = OpenAICompatibleClient(API_KEY, MODEL, BASE_URL, sdk_client=sdk)
        messages = [{"role": "user", "content": "Check the README."}]
        emitted: list[str] = []

        async def on_text(text: str) -> None:
            emitted.append(text)

        turn = await model.complete(messages, tools, on_text=on_text)
        assert emitted == ["Reading."]
        assert turn.tool_calls == (
            ToolCall("call-1", "read_file", '{"path":"README.md"}'),
        )
        messages.extend(
            [
                turn.message,
                {"role": "tool", "tool_call_id": "call-1", "content": "A README"},
            ]
        )
        done = await model.complete(messages, [])

    assert done.text == "Done."
    assert requests[0] == {
        "model": MODEL,
        "messages": [{"role": "user", "content": "Check the README."}],
        "stream": True,
        "tools": tools,
    }
    assert "tools" not in requests[1]
    assert "thinking" not in requests[1]
    assistant = requests[1]["messages"][1]
    assert assistant["reasoning_details"] == [
        {
            "type": "reasoning.text",
            "index": 0,
            "text": "Use a tool.",
            "signature": "reasoning-signature",
        }
    ]
    assert assistant["tool_calls"][0]["extra_content"] == signature
    assert requests[1]["messages"][2]["tool_call_id"] == "call-1"


async def test_connection_failure_after_output_is_sanitized_without_retry():
    attempts = 0
    emitted: list[str] = []

    class FailedStream(httpx2.AsyncByteStream):
        closed = False

        async def __aiter__(self):
            yield _event({"content": "Partial."})
            raise httpx2.ReadError(f"Sensitive provider diagnostic: {API_KEY}")

        async def aclose(self) -> None:
            self.closed = True

    stream = FailedStream()

    def handle(request: httpx2.Request) -> httpx2.Response:
        nonlocal attempts
        attempts += 1
        return httpx2.Response(
            200, headers={"Content-Type": "text/event-stream"}, stream=stream
        )

    async def on_text(text: str) -> None:
        emitted.append(text)

    async with AsyncOpenAI(
        api_key=API_KEY,
        base_url=BASE_URL,
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handle)),
    ) as sdk:
        model = OpenAICompatibleClient(API_KEY, MODEL, BASE_URL, sdk_client=sdk)
        with pytest.raises(ModelProviderError, match="connection") as error:
            await model.complete([], [], on_text=on_text)

    assert attempts == 1
    assert emitted == ["Partial."]
    assert stream.closed
    assert API_KEY not in str(error.value)
    assert error.value.__context__ is None


async def test_vendor_endpoint_does_not_receive_ambient_openai_headers(monkeypatch):
    monkeypatch.setenv(
        "OPENAI_CUSTOM_HEADERS",
        "authorization: Bearer ambient-key\nX-OpenAI-Private: ambient-value",
    )

    def handle(request: httpx2.Request) -> httpx2.Response:
        assert request.headers["Authorization"] == f"Bearer {API_KEY}"
        assert "X-OpenAI-Private" not in request.headers
        return _events(_event({"content": "Done."}, finish_reason="stop"))

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handle)) as http:
        monkeypatch.setattr(
            openai_compatible,
            "AsyncOpenAI",
            lambda **kwargs: AsyncOpenAI(http_client=http, **kwargs),
        )
        model = OpenAICompatibleClient(API_KEY, MODEL, BASE_URL)
        turn = await model.complete([], [])

    assert turn.text == "Done."
