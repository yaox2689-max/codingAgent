from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from coding_agent.configuration import PermissionRule
from coding_agent.tools import (
    EditFileInput,
    FindSymbolsInput,
    GetFileOutlineInput,
    ListFilesInput,
    ReadFileInput,
    RunCommandInput,
    SearchTextInput,
)
from coding_agent.workspace import Workspace

Decision = Literal["allow", "ask", "deny"]

_SENSITIVE_NAMES = {
    ".aws",
    ".envrc",
    ".git-credentials",
    ".netrc",
    ".npmrc",
    ".pypirc",
    ".ssh",
    "credentials",
    "credentials.json",
    "id_dsa",
    "id_ecdsa",
    "id_ed25519",
    "id_rsa",
}
_PRIVATE_KEY_SUFFIXES = {".key", ".pem", ".p12", ".pfx", ".ppk"}


@dataclass(frozen=True)
class ApprovalRequest:
    tool_name: str
    description: str

    @property
    def can_remember(self) -> bool:
        return self.tool_name == "edit_file"


class PermissionPolicy:
    def __init__(
        self, auto: bool = False, *, rules: list[PermissionRule] | None = None
    ) -> None:
        self.auto = auto
        self.rules = rules or []
        self._allow_edits = False

    def check(
        self,
        tool_name: str,
        arguments: BaseModel,
        *,
        workspace: Workspace | None = None,
    ) -> Decision:
        decision, _ = self.authorize(tool_name, arguments, workspace=workspace)
        return decision

    def authorize(
        self,
        tool_name: str,
        arguments: BaseModel,
        *,
        workspace: Workspace | None = None,
    ) -> tuple[Decision, Path | None]:
        match tool_name, arguments:
            case "run_command", RunCommandInput(cwd=path):
                decision: Decision = "ask"
            case "edit_file", EditFileInput(path=path):
                decision = "allow" if self._allow_edits else "ask"
            case (
                ("read_file", ReadFileInput(path=path))
                | ("list_files", ListFilesInput(path=path))
                | ("search_text", SearchTextInput(path=path))
                | ("get_file_outline", GetFileOutlineInput(path=path))
                | ("find_symbols", FindSymbolsInput(path=path))
            ):
                decision = "allow"
            case _:
                return "deny", None

        try:
            workspace = workspace if workspace is not None else Workspace(Path.cwd())
            resolved = workspace.resolve(path, for_write=tool_name == "edit_file")
            if tool_name == "run_command" and not resolved.is_dir():
                return "deny", None
            reads_file = tool_name in {"read_file", "get_file_outline"} or (
                tool_name in {"search_text", "find_symbols"} and resolved.is_file()
            )
        except (OSError, ValueError):
            return "deny", None

        relative = resolved.relative_to(workspace.root).as_posix()
        command = arguments.command if isinstance(arguments, RunCommandInput) else ""
        decision = self.decide(tool_name, relative, command, default=decision)
        if (
            tool_name in {"search_text", "find_symbols", "get_file_outline"}
            and resolved.is_file()
        ):
            read_decision = self.decide("read_file", relative, default="allow")
            if read_decision in {"deny", "ask"} and decision != "deny":
                decision = read_decision
        if decision == "deny":
            return "deny", None
        if (
            tool_name == "edit_file"
            and relative.casefold() == ".coding-agent/settings.toml"
        ):
            return "ask", resolved
        if reads_file and (
            is_sensitive_path(Path(path))
            or is_sensitive_path(resolved.relative_to(workspace.root))
        ):
            explicit_ask = any(
                rule.action == "ask"
                and (
                    rule.matches(tool_name, relative, command)
                    or (reads_file and rule.matches("read_file", relative, ""))
                )
                for rule in self.rules
            )
            return ("allow" if self.auto and not explicit_ask else "ask"), resolved
        return decision, resolved

    def decide(
        self,
        tool: str,
        path: str = ".",
        command: str = "",
        *,
        default: Decision = "ask",
    ) -> Decision:
        actions = {
            rule.action for rule in self.rules if rule.matches(tool, path, command)
        }
        for action in ("deny", "ask", "allow"):
            if action in actions:
                return action
        return "allow" if self.auto else default

    def remember_all_edits(self) -> None:
        self._allow_edits = True

    def reset_edit_approval(self) -> None:
        self._allow_edits = False


def is_sensitive_path(path: Path) -> bool:
    parts = tuple(part.casefold() for part in path.parts)
    if any(
        parts[index : index + 2] == (".coding-agent", "state")
        for index in range(len(parts))
    ):
        return True
    return any(
        (name := part.casefold()) in _SENSITIVE_NAMES
        or name == ".env"
        or name.startswith(".env.")
        or Path(name).suffix in _PRIVATE_KEY_SUFFIXES
        for part in path.parts
    )
