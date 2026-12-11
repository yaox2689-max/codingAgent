from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from coding_agent.compaction import (
    compact_context,
    context_size,
    repair_interrupted_tools,
)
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
        *,
        on_state: Callable[[AgentState], None] | None = None,
        context_budget_chars: int = 180_000,
    ) -> None:
        self.model = model
        self.io = io
        self.tool_definitions = tool_definitions
        self.execute_tool = execute_tool
        self.max_steps = max_steps
        self.on_state = on_state
        self.context_budget_chars = context_budget_chars
        self.workspace_dirty_on_start = False

    async def run(
        self,
        task: str,
        system_prompt: str,
        *,
        workspace_summary: str | None = None,
    ) -> AgentResult:
        state = AgentState(list(initial_messages(system_prompt, workspace_summary)))
        state.workspace_dirty = self.workspace_dirty_on_start
        return await self.run_turn(task, state)

    async def run_turn(self, task: str, state: AgentState) -> AgentResult:
        repair_interrupted_tools(state)
        try:
            return await self._run_turn(task, state)
        finally:
            repair_interrupted_tools(state)
            self._save(state)

    def _save(self, state: AgentState) -> None:
        if self.on_state is not None:
            self.on_state(state)

    async def _run_turn(self, task: str, state: AgentState) -> AgentResult:
        state.messages.append({"role": "user", "content": task})
        state.last_call = None
        state.consecutive_calls = 0
        state.verification_reminders = 0
        self._save(state)
        for _ in range(self.max_steps):
            if (
                context_size(state.messages) + context_size(self.tool_definitions)
                > self.context_budget_chars
            ):
                await compact_context(
                    state,
                    self.model,
                    budget_chars=self.context_budget_chars
                    - context_size(self.tool_definitions),
                )
                self._save(state)
            streamed = False

            async def on_text(text: str) -> None:
                nonlocal streamed
                streamed = True
                if not state.workspace_dirty:
                    await self.io.write_text(text)

            turn = await self.model.complete(
                state.messages, self.tool_definitions, on_text=on_text
            )
            if not turn.tool_calls and state.workspace_dirty:
                if state.verification_reminders < 2:
                    state.messages.append(
                        {"role": "user", "content": _VERIFICATION_REMINDER}
                    )
                    state.verification_reminders += 1
                    continue
                state.messages.append(
                    {"role": "assistant", "content": _UNVERIFIED_SUMMARY}
                )
                await self.io.write_text(_UNVERIFIED_SUMMARY)
                return AgentResult(
                    text=_UNVERIFIED_SUMMARY,
                    status="unverified",
                    changed_files=tuple(sorted(state.changed_files)),
                    verification_command=None,
                )

            state.messages.append(turn.message)
            self._save(state)
            if not turn.tool_calls:
                if turn.text and not streamed:
                    await self.io.write_text(turn.text)
                return AgentResult(
                    text=turn.text,
                    status="verified",
                    changed_files=tuple(sorted(state.changed_files)),
                    verification_command=state.verification_command,
                )

            if turn.text and not streamed and not state.workspace_dirty:
                await self.io.write_text(turn.text)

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
                self._save(state)
                await self.io.show_tool_result(result)

        limit_summary = f"Reached the maximum of {self.max_steps} model steps."
        state.messages.append({"role": "assistant", "content": limit_summary})
        return AgentResult(
            text=limit_summary,
            status="failed",
            changed_files=tuple(sorted(state.changed_files)),
            verification_command=state.verification_command,
        )
