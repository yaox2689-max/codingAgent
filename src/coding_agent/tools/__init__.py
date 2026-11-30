from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from coding_agent.agent import AgentIO, ToolCall, ToolResult
from coding_agent.workspace import Workspace

if TYPE_CHECKING:
    from coding_agent.permissions import PermissionPolicy


class _ToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ListFilesInput(_ToolInput):
    path: str = "."
    max_depth: int = Field(default=4, ge=1)
    max_results: int = Field(default=500, ge=1, le=500)


class ReadFileInput(_ToolInput):
    path: str
    start_line: int = Field(default=1, ge=1)
    end_line: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def check_range(self) -> Self:
        if self.end_line is not None and self.end_line < self.start_line:
            raise ValueError("end_line must be at least start_line")
        return self


class SearchTextInput(_ToolInput):
    pattern: str
    path: str = "."
    glob: str | None = None
    max_results: int = Field(default=100, ge=1, le=100)


class EditFileInput(_ToolInput):
    path: str
    old_text: str
    new_text: str
    expected_sha256: str | None = Field(
        default=None,
        pattern=r"^[0-9a-fA-F]{64}$",
        description="Required for an existing file. Omit for creation.",
    )


class RunCommandInput(_ToolInput):
    command: str
    cwd: str = "."
    timeout_seconds: int = Field(default=120, ge=1, le=900)
    purpose: Literal["inspect", "verify"]


def tool_definitions(include_edit: bool = True) -> list[dict[str, Any]]:
    definitions = (
        ("list_files", "List files under a workspace directory.", ListFilesInput),
        ("read_file", "Read numbered text lines and the file SHA-256.", ReadFileInput),
        ("search_text", "Search workspace text for a pattern.", SearchTextInput),
        (
            "edit_file",
            (
                "Create a file with empty old_text or replace one exact match using "
                "the file's last read hash. Match the original line endings."
            ),
            EditFileInput,
        ),
        (
            "run_command",
            "Run a shell command in a workspace directory.",
            RunCommandInput,
        ),
    )
    return [
        {
            "type": "function",
            "function": {
                "name": name,
                "description": description,
                "parameters": model.model_json_schema(),
            },
        }
        for name, description, model in definitions
        if include_edit or name != "edit_file"
    ]


class LocalTools:
    def __init__(
        self,
        workspace: Workspace,
        policy: PermissionPolicy,
        io: AgentIO,
        *,
        allow_edit: bool = True,
        cancel_event: asyncio.Event | None = None,
    ) -> None:
        self.workspace = workspace
        self.policy = policy
        self.io = io
        self.allow_edit = allow_edit
        self.cancel_event = cancel_event

    async def execute(self, call: ToolCall) -> ToolResult:
        # The tool modules import their input schemas from this package.
        from coding_agent.permissions import ApprovalRequest
        from coding_agent.tools.command import run_command
        from coding_agent.tools.files import edit_file, list_files, read_file
        from coding_agent.tools.search import search_text

        match call.name:
            case "list_files":
                schema: type[_ToolInput] = ListFilesInput
            case "read_file":
                schema = ReadFileInput
            case "search_text":
                schema = SearchTextInput
            case "edit_file":
                schema = EditFileInput
            case "run_command":
                schema = RunCommandInput
            case _:
                return ToolResult("Unknown tool.", is_error=True)

        try:
            arguments = schema.model_validate_json(call.arguments_json)
        except ValidationError as exc:
            return ToolResult(
                f"Invalid arguments for {call.name}.\n{exc.json(include_input=False, include_url=False)}",
                is_error=True,
            )

        if call.name == "edit_file" and not self.allow_edit:
            return ToolResult("File editing is disabled.", is_error=True)
        decision, target = self.policy.authorize(
            call.name, arguments, workspace=self.workspace
        )
        if target is None:
            return ToolResult(f"Permission denied for {call.name}.", is_error=True)
        relative = target.relative_to(self.workspace.root).as_posix()
        if decision == "ask":
            match arguments:
                case ReadFileInput():
                    description = f"Read potentially sensitive file {relative}?"
                case SearchTextInput():
                    description = f"Search potentially sensitive file {relative}?"
                case EditFileInput(path=path):
                    description = f"Edit {path}?"
                case RunCommandInput(command=command):
                    description = f"Command: {command}\nWorking directory: {target}"
                case _:
                    return ToolResult("Unsupported approval request.", is_error=True)
            if not await self.io.approve(ApprovalRequest(call.name, description)):
                return ToolResult(f"Approval declined for {call.name}.", is_error=True)

        if isinstance(arguments, (ReadFileInput, SearchTextInput, EditFileInput)):
            if decision == "ask":
                try:
                    if (
                        self.workspace.resolve(
                            arguments.path,
                            for_write=isinstance(arguments, EditFileInput),
                        )
                        != target
                    ):
                        raise ValueError(
                            "Path resolved to a different target during approval."
                        )
                except (OSError, ValueError) as exc:
                    return ToolResult(str(exc), is_error=True)
            arguments.path = relative

        match arguments:
            case ListFilesInput():
                return await asyncio.to_thread(list_files, self.workspace, arguments)
            case ReadFileInput():
                return await asyncio.to_thread(read_file, self.workspace, arguments)
            case SearchTextInput():
                return await search_text(
                    self.workspace,
                    arguments,
                    include_sensitive=self.policy.auto or decision == "ask",
                )
            case EditFileInput():
                return await asyncio.to_thread(edit_file, self.workspace, arguments)
            case RunCommandInput():
                arguments.cwd = relative
                return await run_command(
                    self.workspace, arguments, self.io.write_text, self.cancel_event
                )
            case _:
                return ToolResult("Unknown tool arguments.", is_error=True)
