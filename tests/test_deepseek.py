from collections.abc import AsyncIterator
from unittest.mock import AsyncMock

import httpx2
import pytest
import pytest_asyncio
from openai import APIConnectionError, APIStatusError, APITimeoutError, AsyncOpenAI
from openai.types.chat import ChatCompletion

from coding_agent.agent import AssistantTurn, ChatModel, ToolCall
from coding_agent.deepseek import DeepSeekClient

pytestmark = pytest.mark.asyncio

API_KEY = "test-deepseek-key"
REQUEST = httpx2.Request("POST", "https://api.deepseek.com/chat/completions")


@pytest_asyncio.fixture
async def sdk_call(
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[tuple[AsyncOpenAI, AsyncMock]]:
    async with AsyncOpenAI(api_key=API_KEY, max_retries=0) as sdk:
        create = AsyncMock()
        monkeypatch.setattr(type(sdk.chat.completions), "create", create)
        yield sdk, create


def completion(content: str | None, *, with_tool_call: bool = False) -> ChatCompletion:
    message = {"role": "assistant", "content": content}
    if with_tool_call:
        message["tool_calls"] = [
            {
                "id": "call-1",
                "type": "function",
                "function": {"name": "lookup", "arguments": '{ "path": "README.md" }'},
            }
        ]
    return ChatCompletion.model_validate(
        {
            "id": "chatcmpl-1",
            "created": 1,
            "model": "deepseek-flash",
            "object": "chat.completion",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "tool_calls" if with_tool_call else "stop",
                    "message": message,
                }
            ],
        }
    )


def status_error(status: int) -> APIStatusError:
    message = f"Provider diagnostic containing {API_KEY}"
    return APIStatusError(
        message,
        response=httpx2.Response(status, request=REQUEST),
        body={"message": message, "type": "api_error"},
    )


@pytest.mark.parametrize("content", ["I will check the README.", None])
async def test_complete_maps_request_and_preserves_tool_call(sdk_call, content):
    sdk, create = sdk_call
    create.return_value = completion(content, with_tool_call=True)
    model: ChatModel = DeepSeekClient(API_KEY, sdk_client=sdk)
    messages = [{"role": "user", "content": "What is in the README?"}]
    tools = [
        {
            "type": "function",
            "function": {
                "name": "lookup",
                "parameters": {
                    "type": "object",
                    "properties": {"path": {"type": "string"}},
                },
            },
        }
    ]

    async def on_text(text: str) -> None:
        pytest.fail(f"Non-streaming completions should not call on_text with {text!r}")

    turn = await model.complete(messages, tools, on_text=on_text)

    create.assert_awaited_once_with(
        model="deepseek-flash",
        messages=messages,
        tools=tools,
        stream=False,
        extra_body={"thinking": {"type": "disabled"}},
    )
    assert turn == AssistantTurn(
        message={
            "role": "assistant",
            "content": content,
            "tool_calls": [
                {
                    "id": "call-1",
                    "type": "function",
                    "function": {
                        "name": "lookup",
                        "arguments": '{ "path": "README.md" }',
                    },
                }
            ],
        },
        text=content or "",
        tool_calls=(ToolCall("call-1", "lookup", '{ "path": "README.md" }'),),
    )


async def test_complete_preserves_explicitly_empty_tool_calls(sdk_call):
    sdk, create = sdk_call
    response = completion("Done.")
    response.choices[0].message.tool_calls = []
    create.return_value = response
    model = DeepSeekClient(API_KEY, sdk_client=sdk)

    turn = await model.complete([], [])

    assert turn == AssistantTurn(
        {"role": "assistant", "content": "Done.", "tool_calls": []}, "Done.", ()
    )


async def test_complete_returns_success_on_third_attempt(sdk_call):
    sdk, create = sdk_call
    create.side_effect = [status_error(503), status_error(503), completion("Done.")]
    model = DeepSeekClient(API_KEY, model="deepseek-v4-pro", sdk_client=sdk)

    turn = await model.complete([], [])

    assert turn == AssistantTurn({"role": "assistant", "content": "Done."}, "Done.", ())
    assert create.await_count == 3
    assert all(
        call.kwargs["model"] == "deepseek-v4-pro" for call in create.await_args_list
    )


@pytest.mark.parametrize(
    ("error", "diagnostic"),
    [
        (status_error(429), "HTTP 429"),
        (status_error(500), "HTTP 500"),
        (status_error(503), "HTTP 503"),
        (status_error(504), "HTTP 504"),
        (
            APIConnectionError(
                message=f"Connection error for {API_KEY}", request=REQUEST
            ),
            "connection",
        ),
        (APITimeoutError(request=REQUEST), "timed out"),
    ],
    ids=["429", "500", "503", "504", "connection", "timeout"],
)
async def test_complete_stops_after_three_retryable_failures(
    sdk_call, error, diagnostic
):
    sdk, create = sdk_call
    create.side_effect = error
    model = DeepSeekClient(API_KEY, sdk_client=sdk)

    with pytest.raises(RuntimeError, match=diagnostic) as exc_info:
        await model.complete([], [])

    assert create.await_count == 3
    assert API_KEY not in str(exc_info.value)
    assert exc_info.value.__context__ is None


@pytest.mark.parametrize("status", [400, 401, 402, 422, 502])
async def test_complete_reports_other_status_errors_without_retrying(sdk_call, status):
    sdk, create = sdk_call
    create.side_effect = status_error(status)
    model = DeepSeekClient(API_KEY, sdk_client=sdk)

    with pytest.raises(RuntimeError, match=f"DeepSeek.*HTTP {status}") as exc_info:
        await model.complete([], [])

    assert create.await_count == 1
    assert API_KEY not in str(exc_info.value)
    assert exc_info.value.__context__ is None
