import asyncio
from collections.abc import Awaitable, Callable
from random import uniform
from typing import Any, cast

from openai import (
    APIConnectionError,
    APIError,
    APIStatusError,
    APITimeoutError,
    AsyncOpenAI,
)
from openai.types.chat import (
    ChatCompletionChunk,
    ChatCompletionMessageParam,
    ChatCompletionToolUnionParam,
)

from coding_agent.agent import AssistantTurn, ToolCall

_MAX_ATTEMPTS = 3
_RETRYABLE_STATUS = {429, 500, 503, 504}
_STATUS_DETAIL = {
    400: "invalid request",
    401: "authentication failed",
    402: "insufficient balance",
    422: "invalid request parameters",
    429: "rate limit exceeded",
    500: "server error",
    503: "service unavailable",
    504: "gateway timeout",
}


class DeepSeekError(RuntimeError):
    """A DeepSeek failure that can be shown to the user."""


class DeepSeekClient:
    def __init__(
        self,
        api_key: str,
        model: str = "deepseek-flash",
        base_url: str = "https://api.deepseek.com",
        sdk_client: AsyncOpenAI | None = None,
    ) -> None:
        self._model = model
        if sdk_client is None:
            sdk_client = AsyncOpenAI(api_key=api_key, base_url=base_url, max_retries=0)
        elif sdk_client.max_retries != 0:
            sdk_client = sdk_client.with_options(max_retries=0)
        self._sdk_client = sdk_client

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        on_text: Callable[[str], Awaitable[None]] | None = None,
    ) -> AssistantTurn:
        attempt = 1
        while True:
            try:
                if tools:
                    stream = await self._sdk_client.chat.completions.create(
                        model=self._model,
                        messages=cast(list[ChatCompletionMessageParam], messages),
                        tools=cast(list[ChatCompletionToolUnionParam], tools),
                        stream=True,
                        extra_body={"thinking": {"type": "disabled"}},
                    )
                else:
                    stream = await self._sdk_client.chat.completions.create(
                        model=self._model,
                        messages=cast(list[ChatCompletionMessageParam], messages),
                        stream=True,
                        extra_body={"thinking": {"type": "disabled"}},
                    )
                return await _stream_assistant_turn(stream, on_text)
            except APIStatusError as exc:
                status = exc.status_code
                retryable = status in _RETRYABLE_STATUS
                detail = _STATUS_DETAIL.get(status)
                failure = f"HTTP {status} ({detail})" if detail else f"HTTP {status}"
            except APIConnectionError as exc:
                retryable = True
                failure = (
                    "request timed out"
                    if isinstance(exc, APITimeoutError)
                    else "connection error"
                )
            except APIError:
                retryable = False
                failure = "stream error"

            # Provider diagnostics may include credentials, so keep them out of the error chain.
            if not retryable or attempt == _MAX_ATTEMPTS:
                raise DeepSeekError(f"DeepSeek request failed ({failure}).")
            await asyncio.sleep(0.1 * 2 ** (attempt - 1) + uniform(0, 0.05))
            attempt += 1


async def _stream_assistant_turn(
    stream: Any,
    on_text: Callable[[str], Awaitable[None]] | None,
) -> AssistantTurn:
    text_parts: list[str] = []
    tool_parts: dict[int, dict[str, str]] = {}
    saw_tool_calls = False
    finish_reason: str | None = None
    try:
        async for chunk in stream:
            chunk = cast(ChatCompletionChunk, chunk)
            for choice in chunk.choices:
                if choice.index != 0:
                    continue
                delta = choice.delta
                if choice.finish_reason is not None:
                    finish_reason = choice.finish_reason
                if delta.content:
                    text_parts.append(delta.content)
                    if on_text is not None:
                        await on_text(delta.content)
                if "tool_calls" in delta.model_fields_set:
                    saw_tool_calls = True
                for call in delta.tool_calls or ():
                    parts = tool_parts.setdefault(
                        call.index,
                        {"id": "", "type": "", "name": "", "arguments": ""},
                    )
                    if call.id:
                        parts["id"] += call.id
                    if call.type:
                        parts["type"] += call.type
                    if call.function is not None:
                        if call.function.name:
                            parts["name"] += call.function.name
                        if call.function.arguments:
                            parts["arguments"] += call.function.arguments
    finally:
        await asyncio.shield(stream.close())

    if finish_reason is None:
        raise DeepSeekError("DeepSeek returned an incomplete streamed response.")
    if finish_reason == "length":
        raise DeepSeekError("DeepSeek response was truncated by the provider.")
    if finish_reason not in {"stop", "tool_calls"}:
        raise DeepSeekError(
            f"DeepSeek response ended unexpectedly ({finish_reason})."
        )

    calls: list[ToolCall] = []
    message_calls: list[dict[str, Any]] = []
    for index in sorted(tool_parts):
        parts = tool_parts[index]
        if parts["type"] not in {"", "function"}:
            raise DeepSeekError("DeepSeek returned an unsupported tool call type.")
        if not parts["id"] or not parts["name"]:
            raise DeepSeekError("DeepSeek returned an incomplete tool call.")
        calls.append(ToolCall(parts["id"], parts["name"], parts["arguments"]))
        message_calls.append(
            {
                "id": parts["id"],
                "type": "function",
                "function": {
                    "name": parts["name"],
                    "arguments": parts["arguments"],
                },
            }
        )

    text = "".join(text_parts)
    message: dict[str, Any] = {"role": "assistant", "content": text or None}
    if saw_tool_calls:
        message["tool_calls"] = message_calls
    return AssistantTurn(message, text, tuple(calls))
