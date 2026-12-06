from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from coding_agent.context import initial_messages

_VERIFICATION_REMINDER = (
    "You changed files but have not successfully verified the latest changes. "
    "Run the most relevant tests, lint, build, or other check now. If no useful "
    "verification is possible, explain why in the final answer."
)
_UNVERIFIED_SUMMARY = (
    "The latest workspace changes could not be verified after two reminders."
)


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
    workspace_may_have_changed: bool = False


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
    verification_reminders: int = 0
    workspace_dirty: bool = False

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

    async def run(
        self,
        task: str,
        system_prompt: str,
        *,
        workspace_summary: str | None = None,
    ) -> AgentResult:
        state = AgentState(
            messages=(
                initial_messages(system_prompt, workspace_summary, task)
                if workspace_summary is not None
                else [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": task},
                ]
            )
        )
        for _ in range(self.max_steps):
            streamed = False
            buffered_text: list[str] = []

            async def on_text(
                text: str, buffered_text: list[str] = buffered_text
            ) -> None:
                nonlocal streamed
                streamed = True
                if state.workspace_dirty and state.verification_command is None:
                    buffered_text.append(text)
                else:
                    await self.io.write_text(text)

            turn = await self.model.complete(
                state.messages, self.tool_definitions, on_text=on_text
            )
            state.messages.append(turn.message)
            if not turn.tool_calls:
                if state.workspace_dirty and state.verification_command is None:
                    if state.verification_reminders < 2:
                        state.messages.append(
                            {"role": "user", "content": _VERIFICATION_REMINDER}
                        )
                        state.verification_reminders += 1
                        continue
                    await self.io.write_text(_UNVERIFIED_SUMMARY)
                    return AgentResult(
                        text=_UNVERIFIED_SUMMARY,
                        status="unverified",
                        changed_files=tuple(sorted(state.changed_files)),
                        verification_command=None,
                    )
                if turn.text and not streamed:
                    await self.io.write_text(turn.text)
                return AgentResult(
                    text=turn.text,
                    status="verified",
                    changed_files=tuple(sorted(state.changed_files)),
                    verification_command=state.verification_command,
                )

            if turn.text and not streamed:
                await self.io.write_text(turn.text)
            elif buffered_text:
                for text in buffered_text:
                    await self.io.write_text(text)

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
                    state.workspace_dirty = True
                    state.verification_command = None
                    state.verification_reminders = 0
                if result.workspace_may_have_changed:
                    state.workspace_dirty = True
                    state.verification_command = None
                    state.verification_reminders = 0
                if not result.is_error and result.verification_command is not None:
                    state.verification_command = result.verification_command
                    state.workspace_dirty = False
                    state.verification_reminders = 0
                await self.io.show_tool_result(result)

        return AgentResult(
            text=f"Reached the maximum of {self.max_steps} model steps.",
            status="failed",
            changed_files=tuple(sorted(state.changed_files)),
            verification_command=state.verification_command,
        )
