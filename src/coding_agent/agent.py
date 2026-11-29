from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments_json: str


@dataclass(frozen=True)
class ToolResult:
    content: str
    is_error: bool = False
    changed_files: tuple[str, ...] = ()
    verification_command: str | None = None


@dataclass(frozen=True)
class AssistantTurn:
    message: dict[str, Any]
    text: str
    tool_calls: tuple[ToolCall, ...]


@dataclass(frozen=True)
class AgentResult:
    text: str
    status: Literal["verified", "unverified", "failed"]
    changed_files: tuple[str, ...]
    verification_command: str | None


class ChatModel(Protocol):
    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        on_text: Callable[[str], Awaitable[None]] | None = None,
    ) -> AssistantTurn: ...


class AgentIO(Protocol):
    async def write_text(self, text: str) -> None: ...
    async def show_tool_call(self, call: ToolCall) -> None: ...
    async def show_tool_result(self, result: ToolResult) -> None: ...
    async def approve(self, request: Any) -> bool: ...


@dataclass
class AgentState:
    messages: list[dict[str, Any]]
    changed_files: set[str] = field(default_factory=set)
    verification_command: str | None = None
    last_call: tuple[str, str] | None = None
    consecutive_calls: int = 0

    def is_repeated_call(self, call: ToolCall) -> bool:
        call_key = (call.name, call.arguments_json)
        if call_key == self.last_call:
            self.consecutive_calls += 1
        else:
            self.last_call = call_key
            self.consecutive_calls = 1
        return self.consecutive_calls >= 3


class CodingAgent:
    def __init__(
        self,
        model: ChatModel,
        io: AgentIO,
        tool_definitions: list[dict[str, Any]],
        execute_tool: Callable[[ToolCall], Awaitable[ToolResult]],
        max_steps: int = 30,
    ) -> None:
        self.model = model
        self.io = io
        self.tool_definitions = tool_definitions
        self.execute_tool = execute_tool
        self.max_steps = max_steps

    async def run(self, task: str, system_prompt: str) -> AgentResult:
        state = AgentState(
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": task},
            ]
        )
        for _ in range(self.max_steps):
            turn = await self.model.complete(state.messages, self.tool_definitions)
            state.messages.append(turn.message)
            if turn.text:
                await self.io.write_text(turn.text)
            if not turn.tool_calls:
                return AgentResult(
                    text=turn.text,
                    status="unverified"
                    if state.changed_files and state.verification_command is None
                    else "verified",
                    changed_files=tuple(sorted(state.changed_files)),
                    verification_command=state.verification_command,
                )

            for call in turn.tool_calls:
                await self.io.show_tool_call(call)
                if state.is_repeated_call(call):
                    result = ToolResult(
                        "Repeated tool call with identical arguments.", is_error=True
                    )
                else:
                    try:
                        result = await self.execute_tool(call)
                    except Exception as exc:  # noqa: BLE001
                        # Any executor failure needs a tool message so the model can recover.
                        result = ToolResult(
                            f"Tool error ({type(exc).__name__}): {exc}", is_error=True
                        )
                state.messages.append(
                    {"role": "tool", "tool_call_id": call.id, "content": result.content}
                )
                if result.changed_files:
                    state.changed_files.update(result.changed_files)
                    state.verification_command = None
                if not result.is_error and result.verification_command is not None:
                    state.verification_command = result.verification_command
                await self.io.show_tool_result(result)

        return AgentResult(
            text=f"Reached the maximum of {self.max_steps} model steps.",
            status="failed",
            changed_files=tuple(sorted(state.changed_files)),
            verification_command=state.verification_command,
        )
