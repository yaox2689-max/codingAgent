import asyncio
from collections.abc import Awaitable, Callable
from random import uniform
from typing import Any, cast

from openai import APIConnectionError, APIStatusError, APITimeoutError, AsyncOpenAI
from openai.types.chat import (
    ChatCompletion,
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
                completion = await self._sdk_client.chat.completions.create(
                    model=self._model,
                    messages=cast(list[ChatCompletionMessageParam], messages),
                    tools=cast(list[ChatCompletionToolUnionParam], tools),
                    stream=False,
                    extra_body={"thinking": {"type": "disabled"}},
                )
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
            else:
                return _assistant_turn(completion)

            # Provider diagnostics may include credentials, so keep them out of the error chain.
            if not retryable or attempt == _MAX_ATTEMPTS:
                raise DeepSeekError(f"DeepSeek request failed ({failure}).")
            await asyncio.sleep(0.1 * 2 ** (attempt - 1) + uniform(0, 0.05))
            attempt += 1


def _assistant_turn(completion: ChatCompletion) -> AssistantTurn:
    if not completion.choices:
        raise DeepSeekError("DeepSeek returned no assistant choice.")

    message = completion.choices[0].message
    transcript: dict[str, Any] = {"role": message.role, "content": message.content}
    calls: list[ToolCall] = []
    if message.tool_calls:
        transcript["tool_calls"] = []
        for call in message.tool_calls:
            if call.type != "function":
                raise DeepSeekError("DeepSeek returned an unsupported tool call type.")
            calls.append(ToolCall(call.id, call.function.name, call.function.arguments))
            transcript["tool_calls"].append(call.model_dump())
    return AssistantTurn(transcript, message.content or "", tuple(calls))
