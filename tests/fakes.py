from collections import deque
from collections.abc import Awaitable, Callable, Iterable
from copy import deepcopy
from typing import Any

from coding_agent.agent import AssistantTurn, ToolCall, ToolResult


class FakeModel:
    def __init__(self, turns: Iterable[AssistantTurn]) -> None:
        self.turns = deque(turns)
        self.messages: list[list[dict[str, Any]]] = []

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        on_text: Callable[[str], Awaitable[None]] | None = None,
    ) -> AssistantTurn:
        self.messages.append(deepcopy(messages))
        return self.turns.popleft()


class FakeIO:
    def __init__(self, approved: bool = True) -> None:
        self.approved = approved
        self.texts: list[str] = []
        self.tool_calls: list[ToolCall] = []
        self.tool_results: list[ToolResult] = []
        self.approval_requests: list[Any] = []

    async def write_text(self, text: str) -> None:
        self.texts.append(text)

    async def show_tool_call(self, call: ToolCall) -> None:
        self.tool_calls.append(call)

    async def show_tool_result(self, result: ToolResult) -> None:
        self.tool_results.append(result)

    async def approve(self, request: Any) -> bool:
        self.approval_requests.append(request)
        return self.approved


class ScriptedExecutor:
    def __init__(self, results: Iterable[ToolResult | Exception]) -> None:
        self.results = deque(results)
        self.calls: list[ToolCall] = []

    async def __call__(self, call: ToolCall) -> ToolResult:
        self.calls.append(call)
        result = self.results.popleft()
        if isinstance(result, Exception):
            raise result
        return result


def assistant_turn(
    text: str = "", tool_calls: tuple[ToolCall, ...] = ()
) -> AssistantTurn:
    message: dict[str, Any] = {"role": "assistant", "content": text or None}
    if tool_calls:
        message["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": call.name, "arguments": call.arguments_json},
            }
            for call in tool_calls
        ]
    return AssistantTurn(message, text, tool_calls)
