import asyncio
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from json import JSONDecodeError
from random import uniform
from typing import Any, ClassVar, cast
from urllib.parse import urlsplit

from httpx2 import TimeoutException, TransportError
from openai import (
    APIConnectionError,
    APIError,
    APIStatusError,
    APITimeoutError,
    AsyncOpenAI,
    Omit,
    omit,
)
from openai.types.chat import (
    ChatCompletionChunk,
    ChatCompletionMessageParam,
    ChatCompletionToolUnionParam,
)

from coding_agent.agent import AssistantTurn, ToolCall
from coding_agent.telemetry import (
    ModelResponseError,
    TokenUsage,
)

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


class ModelProviderError(ModelResponseError):
    """A provider failure that can be shown to the user."""


@dataclass
class _ToolCallParts:
    id: str = ""
    name: str = ""
    arguments: str = ""
    extra_content: dict[str, Any] | None = None


class OpenAICompatibleClient:
    _provider_name = "Model provider"
    _error_type: type[ModelProviderError] = ModelProviderError
    _extra_body: ClassVar[dict[str, Any] | None] = None
    _preserve_empty_tool_calls = False

    def __init__(
        self,
        api_key: str,
        model: str,
        base_url: str,
        *,
        max_output_tokens: int | None = None,
        sdk_client: AsyncOpenAI | None = None,
    ) -> None:
        self._stream_usage = True
        self._max_output_tokens = max_output_tokens
        self._model = model
        self._omitted_headers: dict[str, Omit] = {}
        if sdk_client is None:
            default_headers = None
            if not _is_openai_host(urlsplit(base_url).hostname):
                # Use this provider's credential even if the SDK imports OpenAI headers.
                default_headers = {"Authorization": f"Bearer {api_key}"}
                for line in os.environ.get("OPENAI_CUSTOM_HEADERS", "").split("\n"):
                    name, separator, _ = line.partition(":")
                    name = name.strip()
                    if separator and name.casefold() != "authorization":
                        self._omitted_headers[name] = omit
            sdk_client = AsyncOpenAI(
                api_key=api_key,
                base_url=base_url,
                max_retries=0,
                default_headers=default_headers,
            )
        elif sdk_client.max_retries != 0:
            sdk_client = sdk_client.with_options(max_retries=0)
        self._sdk_client = sdk_client
        if not _is_openai_host(sdk_client.base_url.host):
            self._omitted_headers.update(
                {"OpenAI-Organization": omit, "OpenAI-Project": omit}
            )

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        on_text: Callable[[str], Awaitable[None]] | None = None,
    ) -> AssistantTurn:
        options: dict[str, Any] = {}
        if self._stream_usage:
            options["stream_options"] = {"include_usage": True}
        if self._max_output_tokens is not None:
            options["max_tokens"] = self._max_output_tokens
        if tools:
            options["tools"] = cast(list[ChatCompletionToolUnionParam], tools)
        if self._extra_body is not None:
            options["extra_body"] = self._extra_body

        if self._omitted_headers:
            options["extra_headers"] = self._omitted_headers

        text_emitted = False

        async def emit(text: str) -> None:
            nonlocal text_emitted
            if on_text is not None:
                text_emitted = True
                await on_text(text)

        attempt = 1
        while True:
            try:
                stream = await self._sdk_client.chat.completions.create(
                    model=self._model,
                    messages=cast(list[ChatCompletionMessageParam], messages),
                    stream=True,
                    **options,
                )
                return await self._stream_assistant_turn(stream, emit)
            except APIStatusError as exc:
                status = exc.status_code
                if (
                    status in {400, 422}
                    and "stream_options" in options
                    and not text_emitted
                    and "stream_options" in str(exc.body).lower()
                    and any(
                        word in str(exc.body).lower()
                        for word in (
                            "unsupported",
                            "unknown",
                            "unrecognized",
                            "not supported",
                            "not permitted",
                            "unexpected",
                        )
                    )
                ):
                    self._stream_usage = False
                    del options["stream_options"]
                    continue
                retryable = status in _RETRYABLE_STATUS
                detail = _STATUS_DETAIL.get(status)
                failure = f"HTTP {status} ({detail})" if detail else f"HTTP {status}"
            except (APIConnectionError, TransportError) as exc:
                retryable = True
                failure = (
                    "request timed out"
                    if isinstance(exc, (APITimeoutError, TimeoutException))
                    else "connection error"
                )
            except (APIError, JSONDecodeError):
                retryable = False
                failure = "stream error"

            # A retry could duplicate text that has already reached the caller.
            if not retryable or text_emitted or attempt == _MAX_ATTEMPTS:
                break
            await asyncio.sleep(0.1 * 2 ** (attempt - 1) + uniform(0, 0.05))
            attempt += 1

        # Raise outside the handler so raw provider diagnostics are not chained.
        raise self._error_type(f"{self._provider_name} request failed ({failure}).")

    async def _stream_assistant_turn(
        self,
        stream: Any,
        on_text: Callable[[str], Awaitable[None]],
    ) -> AssistantTurn:
        text_parts: list[str] = []
        tool_parts: dict[int, _ToolCallParts] = {}
        message_extensions: dict[str, Any] = {}
        reasoning_details: list[dict[str, Any]] = []
        usage = None
        saw_tool_calls = False
        finish_reason: str | None = None
        cancelled = failed = False
        try:
            try:
                async for chunk in stream:
                    chunk = cast(ChatCompletionChunk, chunk)
                    if chunk.usage is not None:
                        reported = chunk.usage
                        cached = getattr(
                            reported.prompt_tokens_details, "cached_tokens", None
                        )
                        if cached is None:
                            cached = (reported.model_extra or {}).get(
                                "prompt_cache_hit_tokens", 0
                            )
                        if all(
                            type(n) is int and n >= 0
                            for n in (
                                reported.prompt_tokens,
                                reported.completion_tokens,
                                cached,
                            )
                        ):
                            usage = TokenUsage(
                                reported.prompt_tokens,
                                reported.completion_tokens,
                                cached,
                            )
                    for choice in chunk.choices:
                        if choice.index != 0:
                            continue
                        delta = choice.delta
                        if choice.finish_reason is not None:
                            finish_reason = choice.finish_reason
                        if delta.content:
                            text_parts.append(delta.content)
                            await on_text(delta.content)
                        if "tool_calls" in delta.model_fields_set:
                            saw_tool_calls = True
                        _collect_message_extensions(
                            message_extensions,
                            reasoning_details,
                            delta.model_extra or {},
                        )
                        for position, call in enumerate(delta.tool_calls or ()):
                            if call.type not in {None, "function"}:
                                raise self._error_type(
                                    f"{self._provider_name} returned an unsupported tool call type.",
                                    usage=usage,
                                )
                            # Some gateways omit the index on complete calls.
                            index = getattr(call, "index", None)
                            parts = tool_parts.setdefault(
                                position if index is None else index, _ToolCallParts()
                            )
                            if call.id and call.id != parts.id:
                                parts.id += call.id
                            if call.function is not None:
                                if call.function.name:
                                    parts.name += call.function.name
                                if call.function.arguments:
                                    parts.arguments += call.function.arguments
                            extra_content = (call.model_extra or {}).get(
                                "extra_content"
                            )
                            if isinstance(extra_content, dict):
                                parts.extra_content = {
                                    **(parts.extra_content or {}),
                                    **extra_content,
                                }
            finally:
                await asyncio.shield(stream.close())
        except asyncio.CancelledError:
            if usage is None:
                raise
            cancelled = True
        except (APIError, TransportError, JSONDecodeError):
            if usage is None:
                raise
            failed = True
        # Raise outside the handlers so private provider diagnostics are not chained.
        if cancelled:
            # Python 3.12's asyncio.timeout checks for this exact exception class.
            cancellation = asyncio.CancelledError("Model request cancelled.")
            cancellation.__dict__["usage"] = usage
            raise cancellation
        if failed:
            raise self._error_type(
                f"{self._provider_name} request failed (stream error).", usage=usage
            )

        if finish_reason is None:
            raise self._error_type(
                f"{self._provider_name} returned an incomplete streamed response.",
                usage=usage,
            )
        if finish_reason == "length":
            raise self._error_type(
                f"{self._provider_name} response was truncated by the provider.",
                usage=usage,
            )
        if finish_reason not in {"stop", "tool_calls"}:
            raise self._error_type(
                f"{self._provider_name} response ended unexpectedly.",
                usage=usage,
            )
        if finish_reason == "tool_calls" and not tool_parts:
            raise self._error_type(
                f"{self._provider_name} returned an incomplete tool call.",
                usage=usage,
            )

        calls: list[ToolCall] = []
        message_calls: list[dict[str, Any]] = []
        for _, parts in sorted(tool_parts.items()):
            if not parts.id or not parts.name:
                raise self._error_type(
                    f"{self._provider_name} returned an incomplete tool call.",
                    usage=usage,
                )
            calls.append(ToolCall(parts.id, parts.name, parts.arguments))
            tool_message: dict[str, Any] = {
                "id": parts.id,
                "type": "function",
                "function": {"name": parts.name, "arguments": parts.arguments},
            }
            if parts.extra_content:
                tool_message["extra_content"] = parts.extra_content
            message_calls.append(tool_message)

        text = "".join(text_parts)
        message: dict[str, Any] = {
            "role": "assistant",
            "content": text or None,
            **message_extensions,
        }
        if reasoning_details:
            message["reasoning_details"] = reasoning_details
            message.pop("reasoning", None)
        if message_calls or (self._preserve_empty_tool_calls and saw_tool_calls):
            message["tool_calls"] = message_calls
        return AssistantTurn(message, text, tuple(calls), usage)


def _is_openai_host(host: str | None) -> bool:
    return host is not None and (
        host == "api.openai.com" or host.endswith(".api.openai.com")
    )


def _collect_message_extensions(
    message: dict[str, Any],
    reasoning_details: list[dict[str, Any]],
    extensions: dict[str, Any],
) -> None:
    extra_content = extensions.get("extra_content")
    if isinstance(extra_content, dict):
        message.setdefault("extra_content", {}).update(extra_content)
    for key in ("reasoning", "reasoning_content"):
        value = extensions.get(key)
        if isinstance(value, str) and value:
            message[key] = message.get(key, "") + value

    fragments = extensions.get("reasoning_details")
    if not isinstance(fragments, list):
        return
    fields = {"reasoning.text": "text", "reasoning.summary": "summary"}
    for fragment in fragments:
        if not isinstance(fragment, dict):
            continue
        kind = fragment.get("type")
        field = fields.get(kind) if isinstance(kind, str) else None
        previous = reasoning_details[-1] if reasoning_details else {}
        if (
            field is None
            or previous.get("type") != kind
            or any(
                previous.get(key) is not None
                and fragment.get(key) is not None
                and previous[key] != fragment[key]
                for key in ("index", "id")
            )
        ):
            reasoning_details.append(dict(fragment))
            continue
        prior = previous.get(field)
        for key, value in fragment.items():
            if value is not None:
                previous[key] = value
        incoming = fragment.get(field)
        if isinstance(prior, str) and isinstance(incoming, str):
            previous[field] = prior + incoming
