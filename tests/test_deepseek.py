import asyncio
from collections.abc import AsyncIterator, Iterable
from unittest.mock import AsyncMock

import httpx2
import pytest
import pytest_asyncio
from openai import (
    APIConnectionError,
    APIError,
    APIStatusError,
    APITimeoutError,
    AsyncOpenAI,
)
from openai.types.chat import ChatCompletionChunk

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


class FakeStream:
    def __init__(self, chunks: Iterable[ChatCompletionChunk]) -> None:
        self._chunks = iter(chunks)
        self.closed = False

    def __aiter__(self):
        return self

    async def __anext__(self):
        try:
            return next(self._chunks)
        except StopIteration as exc:
            raise StopAsyncIteration from exc

    async def close(self) -> None:
        self.closed = True


_MISSING = object()


def chunk(
    *,
    content: str | None | object = _MISSING,
    tool_calls: list[dict] | object = _MISSING,
    finish_reason: str | None = None,
) -> ChatCompletionChunk:
    delta = {"role": "assistant"}
    if content is not _MISSING:
        delta["content"] = content
    if tool_calls is not _MISSING:
        delta["tool_calls"] = tool_calls
    return ChatCompletionChunk.model_validate(
        {
            "id": "chatcmpl-1",
            "created": 1,
            "model": "deepseek-flash",
            "object": "chat.completion.chunk",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": finish_reason,
                    "delta": delta,
                }
            ],
        }
    )


def completion(content: str | None, *, with_tool_call: bool = False) -> FakeStream:
    calls = _MISSING
    if with_tool_call:
        calls = [
            {
                "index": 0,
                "id": "call-1",
                "type": "function",
                "function": {"name": "lookup", "arguments": '{ "path": "README.md" }'},
            }
        ]
    reason = "tool_calls" if with_tool_call else "stop"
    return FakeStream(
        [chunk(content=content, tool_calls=calls), chunk(finish_reason=reason)]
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

    emitted = []

    async def on_text(text: str) -> None:
        emitted.append(text)

    turn = await model.complete(messages, tools, on_text=on_text)

    create.assert_awaited_once_with(
        model="deepseek-flash",
        messages=messages,
        tools=tools,
        stream=True,
        stream_options={"include_usage": True},
        extra_body={"thinking": {"type": "disabled"}},
    )
    assert emitted == ([content] if content else [])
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
    create.return_value = FakeStream(
        [chunk(content="Done.", tool_calls=[]), chunk(finish_reason="stop")]
    )
    model = DeepSeekClient(API_KEY, sdk_client=sdk)

    turn = await model.complete([], [])

    assert turn == AssistantTurn(
        {"role": "assistant", "content": "Done.", "tool_calls": []}, "Done.", ()
    )


async def test_stream_aggregates_text_and_tool_fragments_by_index(sdk_call):
    sdk, create = sdk_call
    stream = FakeStream(
        [
            chunk(content="I "),
            chunk(
                content="found ",
                tool_calls=[
                    {
                        "index": 1,
                        "id": "call-2",
                        "type": "function",
                        "function": {
                            "name": "search_text",
                            "arguments": '{"pattern":"',
                        },
                    }
                ],
            ),
            chunk(
                content="it.",
                tool_calls=[
                    {
                        "index": 0,
                        "id": "call-1",
                        "type": "function",
                        "function": {
                            "name": "read_file",
                            "arguments": '{"path":"',
                        },
                    }
                ],
            ),
            chunk(
                tool_calls=[
                    {"index": 0, "function": {"arguments": 'app.py"}'}},
                    {"index": 1, "function": {"arguments": 'bug"}'}},
                ]
            ),
            chunk(finish_reason="tool_calls"),
        ]
    )
    create.return_value = stream
    emitted = []

    async def on_text(text: str) -> None:
        emitted.append(text)

    turn = await DeepSeekClient(API_KEY, sdk_client=sdk).complete(
        [], [], on_text=on_text
    )

    assert emitted == ["I ", "found ", "it."]
    assert turn.text == "I found it."
    assert turn.tool_calls == (
        ToolCall("call-1", "read_file", '{"path":"app.py"}'),
        ToolCall("call-2", "search_text", '{"pattern":"bug"}'),
    )
    assert stream.closed


async def test_cancelling_completion_closes_stream(sdk_call):
    sdk, create = sdk_call

    class BlockingStream:
        def __init__(self) -> None:
            self.started = asyncio.Event()
            self.closed = False

        def __aiter__(self):
            return self

        async def __anext__(self):
            self.started.set()
            await asyncio.Event().wait()
            raise StopAsyncIteration

        async def close(self) -> None:
            self.closed = True

    stream = BlockingStream()
    create.return_value = stream
    task = asyncio.create_task(DeepSeekClient(API_KEY, sdk_client=sdk).complete([], []))
    await stream.started.wait()

    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert stream.closed


async def test_stream_without_terminal_finish_reason_is_rejected(sdk_call):
    sdk, create = sdk_call
    create.return_value = FakeStream([chunk(content="partial")])

    with pytest.raises(RuntimeError, match="incomplete"):
        await DeepSeekClient(API_KEY, sdk_client=sdk).complete([], [])


async def test_length_limited_stream_is_rejected(sdk_call):
    sdk, create = sdk_call
    create.return_value = FakeStream(
        [chunk(content="partial"), chunk(finish_reason="length")]
    )

    with pytest.raises(RuntimeError, match="truncated"):
        await DeepSeekClient(API_KEY, sdk_client=sdk).complete([], [])


async def test_sse_api_error_is_sanitized_after_partial_text(sdk_call):
    sdk, create = sdk_call

    class FailingStream:
        def __init__(self) -> None:
            self.index = 0
            self.closed = False

        def __aiter__(self):
            return self

        async def __anext__(self):
            self.index += 1
            if self.index == 1:
                return chunk(content="partial")
            raise APIError(
                f"stream diagnostic containing {API_KEY}", REQUEST, body=None
            )

        async def close(self) -> None:
            self.closed = True

    stream = FailingStream()
    create.return_value = stream
    emitted = []

    async def on_text(text: str) -> None:
        emitted.append(text)

    with pytest.raises(RuntimeError, match="stream error") as exc_info:
        await DeepSeekClient(API_KEY, sdk_client=sdk).complete([], [], on_text=on_text)

    assert emitted == ["partial"]
    assert API_KEY not in str(exc_info.value)
    assert stream.closed


async def test_empty_tool_list_is_omitted_from_provider_request(sdk_call):
    sdk, create = sdk_call
    create.return_value = completion("Done.")

    await DeepSeekClient(API_KEY, sdk_client=sdk).complete([], [])

    assert "tools" not in create.await_args.kwargs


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


@pytest.mark.parametrize("failure", ["api", "connection", "cancel"])
async def test_usage_survives_failure_after_usage_chunk(sdk_call, failure):
    from coding_agent.telemetry import ModelTelemetry

    class FailureAfterUsage(FakeStream):
        async def __anext__(self):
            try:
                return await super().__anext__()
            except StopAsyncIteration:
                pass
            if failure == "cancel":
                raise asyncio.CancelledError(API_KEY)
            if failure == "connection":
                raise APIConnectionError(message=API_KEY, request=REQUEST)
            raise APIError(API_KEY, request=REQUEST, body=None)

    usage = ChatCompletionChunk.model_validate(
        {
            "id": "usage",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "deepseek-flash",
            "choices": [],
            "usage": {
                "prompt_tokens": 10,
                "completion_tokens": 32,
                "total_tokens": 42,
                "prompt_tokens_details": {"cached_tokens": 4},
            },
        }
    )
    sdk, create = sdk_call
    stream = FailureAfterUsage([usage])
    create.return_value = stream
    events = []
    model = ModelTelemetry(DeepSeekClient(API_KEY, sdk_client=sdk), events.append)
    with pytest.raises(
        asyncio.CancelledError if failure == "cancel" else RuntimeError
    ) as error:
        await model.complete([], [])
    assert create.await_count == 1
    assert stream.closed
    assert model.metrics.input_tokens == 10
    assert model.metrics.output_tokens == 32
    assert model.metrics.cached_input_tokens == 4
    assert model.metrics.usage_reported_calls == model.metrics.failed_model_calls == 1
    assert events[-1]["usage"]["output_tokens"] == 32
    assert API_KEY not in str(error.value)
    assert error.value.__context__ is None


async def test_usage_preserving_cancellation_still_converts_to_timeout(sdk_call):
    from coding_agent.telemetry import ModelTelemetry

    class UsageThenWait(FakeStream):
        async def __anext__(self):
            try:
                return await super().__anext__()
            except StopAsyncIteration:
                await asyncio.Event().wait()
                raise

    usage = ChatCompletionChunk.model_validate(
        {
            "id": "usage",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "deepseek-flash",
            "choices": [],
            "usage": {"prompt_tokens": 10, "completion_tokens": 32, "total_tokens": 42},
        }
    )
    sdk, create = sdk_call
    stream = UsageThenWait([usage])
    create.return_value = stream
    model = ModelTelemetry(DeepSeekClient(API_KEY, sdk_client=sdk))
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.02):
            await model.complete([], [])
    assert stream.closed
    assert model.metrics.usage_reported_calls == model.metrics.failed_model_calls == 1
    assert model.metrics.input_tokens == 10
