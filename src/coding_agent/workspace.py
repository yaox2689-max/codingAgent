import os
import subprocess
from pathlib import Path


class Workspace:
    def __init__(self, root: Path):
        self.root = root.resolve(strict=True)
        if not self.root.is_dir():
            raise NotADirectoryError(self.root)

    def resolve(self, relative_path: str, *, for_write: bool = False) -> Path:
        path = Path(relative_path)
        if path.anchor or any(
            part == ".."
            or part.endswith((" ", "."))
            or ":" in part
            or _is_reserved(part)
            for part in path.parts
        ):
            raise ValueError(
                "Expected a relative workspace path without traversal or device names."
            )
        candidate = self.root / path
        resolved = candidate.resolve(strict=False)
        if not resolved.is_relative_to(self.root):
            raise ValueError("Path is outside the workspace.")
        for value in (path, resolved.relative_to(self.root)):
            parts = tuple(part.casefold() for part in value.parts)
            if any(
                parts[index : index + 2] == (".coding-agent", "state")
                for index in range(len(parts))
            ):
                raise ValueError("Agent session state is private to the runtime.")
        if for_write:
            if any(
                part.casefold() == ".git" for part in (*path.parts, *resolved.parts)
            ):
                raise ValueError("Cannot write Git metadata.")
            if not resolved.exists():
                parent = resolved.parent.resolve(strict=True)
                if not parent.is_relative_to(self.root) or not parent.is_dir():
                    raise ValueError("Invalid parent for new file.")
        return resolved

    def summary(self) -> str:
        names = sorted(entry.name for entry in self.root.iterdir())
        listing = ", ".join(names[:50]) or "(empty)"
        if len(names) > 50:
            listing += " [truncated]"
        git = "unavailable"
        try:
            result = subprocess.run(
                [
                    "git",
                    "--no-optional-locks",
                    "-c",
                    "core.fsmonitor=false",
                    "status",
                    "--short",
                    "--branch",
                    "--",
                    ".",
                ],
                cwd=self.root,
                check=False,
                capture_output=True,
                timeout=5,
            )
            if result.returncode == 0:
                lines = result.stdout.decode("utf-8", "replace").splitlines()
                git = "\n".join(lines[:20])
                if len(lines) > 20:
                    git += "\n[truncated]"
        except (OSError, subprocess.TimeoutExpired):
            pass
        return f"Workspace: {self.root}\nTop level: {listing}\nGit status: {git}"


def _is_reserved(part: str) -> bool:
    checker = getattr(os.path, "isreserved", None)
    if checker is not None:
        return bool(checker(part))
    legacy = getattr(Path(part), "is_reserved", None)
    return bool(legacy and legacy())
