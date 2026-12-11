from __future__ import annotations

import re
import tomllib
from fnmatch import fnmatchcase
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from coding_agent.workspace import Workspace

if TYPE_CHECKING:
    from coding_agent.permissions import PermissionPolicy

_TEXT_LIMIT = 64 * 1024


class _SettingsModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PermissionRule(_SettingsModel):
    tool: str
    action: Literal["allow", "ask", "deny"]
    path: str | None = None
    command: str | None = None

    def matches(self, tool: str, path: str, command: str) -> bool:
        return (
            fnmatchcase(tool, self.tool)
            and (
                self.path is None or fnmatchcase(path.casefold(), self.path.casefold())
            )
            and (self.command is None or fnmatchcase(command, self.command))
        )


class Hook(_SettingsModel):
    event: Literal["before_tool", "after_tool"]
    tool: str = "*"
    command: str
    cwd: str = "."
    timeout_seconds: int = Field(default=30, ge=1, le=900)


class MCPServer(_SettingsModel):
    command: str
    args: list[str] = Field(default_factory=list)
    cwd: str = "."
    timeout_seconds: int = Field(default=30, ge=1, le=300)


class Settings(_SettingsModel):
    context_budget_chars: int = Field(default=180_000, ge=8_000, le=1_000_000)
    permissions: list[PermissionRule] = Field(default_factory=list)
    hooks: list[Hook] = Field(default_factory=list)
    mcp_servers: dict[str, MCPServer] = Field(default_factory=dict)


def read_project_text(workspace: Workspace, relative: str) -> str:
    path = workspace.resolve(relative)
    current = workspace.root
    for part in Path(relative).parts:
        current /= part
        if current.is_symlink() or current.is_junction():
            raise ValueError(f"Project configuration cannot use links: {relative}")
    with path.open("rb") as stream:
        data = stream.read(_TEXT_LIMIT + 1)
    if len(data) > _TEXT_LIMIT:
        raise ValueError(f"Project text exceeds {_TEXT_LIMIT} bytes: {relative}")
    return data.decode("utf-8-sig")


def load_settings(workspace: Workspace) -> Settings:
    relative = ".coding-agent/settings.toml"
    if not (workspace.root / relative).exists():
        return Settings()
    try:
        return Settings.model_validate(
            tomllib.loads(read_project_text(workspace, relative))
        )
    except (OSError, ValueError, ValidationError) as exc:
        raise ValueError("Invalid .coding-agent/settings.toml settings.") from exc


class ProjectContext:
    def __init__(
        self, workspace: Workspace, policy: PermissionPolicy | None = None
    ) -> None:
        self.workspace = workspace
        self.policy = policy

    def _can_read(self, relative: str) -> bool:
        return (
            self.policy is None
            or self.policy.decide("read_file", relative, default="allow") == "allow"
        )

    def instructions_for(self, relative: str) -> str:
        target = self.workspace.resolve(relative)
        directory = target if target.is_dir() else target.parent
        ancestors = [self.workspace.root]
        ancestors.extend(
            reversed(
                [
                    parent
                    for parent in (directory, *directory.parents)
                    if parent != self.workspace.root
                    and parent.is_relative_to(self.workspace.root)
                ]
            )
        )
        blocks = []
        for ancestor in ancestors:
            for name in ("AGENTS.md", "CLAUDE.md"):
                path = ancestor / name
                if path.is_file():
                    relative_name = path.relative_to(self.workspace.root).as_posix()
                    if not self._can_read(relative_name):
                        blocks.append(
                            f"Project instructions at {relative_name} were withheld by permission rules. Request read_file if needed."
                        )
                        continue
                    text = read_project_text(self.workspace, relative_name)
                    blocks.append(f"Project instructions from {relative_name}\n{text}")
        return "\n\n".join(blocks)

    def skills(self) -> dict[str, str]:
        found: dict[str, str] = {}
        for directory in (".agents/skills", ".coding-agent/skills"):
            root = self.workspace.root / directory
            if root.is_symlink() or root.is_junction():
                raise ValueError("Skill directories cannot use links.")
            if not root.is_dir():
                continue
            for child in sorted(root.iterdir()):
                if (
                    re.fullmatch(r"[A-Za-z0-9_-]{1,64}", child.name)
                    and (child / "SKILL.md").is_file()
                ):
                    found[child.name] = f"{directory}/{child.name}/SKILL.md"
        return found

    def skill_catalog(self) -> str:
        catalog = []
        for name, relative in self.skills().items():
            if not self._can_read(relative):
                continue
            text = read_project_text(self.workspace, relative)
            description = next(
                (
                    line.partition(":")[2].strip().strip("\"'")
                    for line in text.splitlines()[:30]
                    if line.startswith("description:")
                ),
                "Project workflow",
            )
            catalog.append(f"{name} — {description[:300]}")
        return "\n".join(catalog)

    def load_skill(self, name: str, arguments: str = "") -> str:
        relative = self.skills().get(name)
        if relative is None:
            raise ValueError(f"Unknown skill: {name}")
        return f"Skill {name} from {relative}\n" + read_project_text(
            self.workspace, relative
        ).replace("$ARGUMENTS", arguments)
