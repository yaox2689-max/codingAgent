from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from coding_agent.tools import (
    EditFileInput,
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
    def __init__(self, auto: bool = False) -> None:
        self.auto = auto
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
            ):
                decision = "allow"
            case _:
                return "deny", None

        try:
            workspace = workspace if workspace is not None else Workspace(Path.cwd())
            resolved = workspace.resolve(path, for_write=tool_name == "edit_file")
            if tool_name == "run_command" and not resolved.is_dir():
                return "deny", None
            reads_file = tool_name == "read_file" or (
                tool_name == "search_text" and resolved.is_file()
            )
        except (OSError, ValueError):
            return "deny", None

        if reads_file and (
            is_sensitive_path(Path(path))
            or is_sensitive_path(resolved.relative_to(workspace.root))
        ):
            decision = "ask"
        return ("allow" if self.auto else decision), resolved

    def remember_all_edits(self) -> None:
        self._allow_edits = True


def is_sensitive_path(path: Path) -> bool:
    return any(
        (name := part.casefold()) in _SENSITIVE_NAMES
        or name == ".env"
        or name.startswith(".env.")
        or Path(name).suffix in _PRIVATE_KEY_SUFFIXES
        for part in path.parts
    )
