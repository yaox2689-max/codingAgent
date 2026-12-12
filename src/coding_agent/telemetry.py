from __future__ import annotations

import math
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, fields
from time import perf_counter
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from coding_agent.agent import AssistantTurn, ChatModel


@dataclass(frozen=True)
class TokenUsage:
    input_tokens: int
    output_tokens: int
    cached_input_tokens: int = 0

    def __post_init__(self) -> None:
        if any(type(value) is not int or value < 0 for value in asdict(self).values()):
            raise ValueError("Token counts must be nonnegative integers.")

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


@dataclass
class RunMetrics:
    model_calls: int = 0
    failed_model_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    usage_reported_calls: int = 0
    model_seconds: float = 0.0
    tool_calls: int = 0
    tool_errors: int = 0
    tool_seconds: float = 0.0
    compactions: int = 0

    @classmethod
    def from_dict(cls, raw: Any) -> RunMetrics:
        if not isinstance(raw, dict) or raw.keys() - {f.name for f in fields(cls)}:
            raise ValueError("Invalid metrics record.")
        for name, value in raw.items():
            if name.endswith("_seconds"):
                valid = (
                    type(value) in (int, float)
                    and 0 <= value <= 1.7976931348623157e308
                    and math.isfinite(value)
                )
            else:
                valid = type(value) is int and value >= 0
            if not valid:
                raise ValueError(f"Invalid metric {name}.")
        return cls(**raw)


class ModelBudgetExceeded(RuntimeError):
    pass


class ModelResponseError(RuntimeError):
    """A sanitized model failure that can retain validated response usage."""

    def __init__(self, message: str, *, usage: TokenUsage | None = None):
        super().__init__(message)
        self.usage = usage


class ModelTelemetry:
    def __init__(
        self, model: ChatModel, on_event: Callable[[dict[str, Any]], None] | None = None
    ):
        self.model = model
        self.on_event = on_event
        self.begin_turn(RunMetrics())

    def begin_turn(
        self, metrics: RunMetrics, *, max_model_calls: int | None = None
    ) -> None:
        self.metrics = metrics
        self.limit = max_model_calls
        self.turn_calls = 0

    def emit(self, event: str, **details: Any) -> None:
        if self.on_event is not None:
            self.on_event({"event": event, **details})

    def _record_usage(self, usage: TokenUsage | None) -> None:
        if usage is not None:
            self.metrics.input_tokens += usage.input_tokens
            self.metrics.output_tokens += usage.output_tokens
            self.metrics.cached_input_tokens += usage.cached_input_tokens
            self.metrics.usage_reported_calls += 1

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        on_text: Callable[[str], Awaitable[None]] | None = None,
    ) -> AssistantTurn:
        if self.limit is not None and self.turn_calls >= self.limit:
            raise ModelBudgetExceeded("Model call budget exhausted.")
        self.turn_calls += 1
        self.metrics.model_calls += 1
        call = self.metrics.model_calls
        self.emit("model_started", model_call=call)
        start = perf_counter()
        try:
            turn = await self.model.complete(messages, tools, on_text=on_text)
        except BaseException as exc:
            duration = perf_counter() - start
            self.metrics.model_seconds += duration
            self.metrics.failed_model_calls += 1
            reported_usage = getattr(exc, "usage", None)
            usage = reported_usage if isinstance(reported_usage, TokenUsage) else None
            self._record_usage(usage)
            self.emit(
                "model_failed",
                model_call=call,
                duration_seconds=duration,
                error_type=type(exc).__name__,
                usage=asdict(usage) if usage is not None else None,
            )
            raise
        duration = perf_counter() - start
        self.metrics.model_seconds += duration
        usage = turn.usage
        self._record_usage(usage)
        self.emit(
            "model_completed",
            model_call=call,
            duration_seconds=duration,
            usage=asdict(usage) if usage is not None else None,
        )
        return turn
