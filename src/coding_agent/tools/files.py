from __future__ import annotations

import ast
import codecs
import difflib
import hashlib
import io
import os
import re
import stat
import subprocess
import tempfile
from collections.abc import Iterator
from itertools import islice
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING

from coding_agent.agent import ToolResult
from coding_agent.context import truncate_utf8_for_model
from coding_agent.tools import EditFileInput, ListFilesInput, ReadFileInput
from coding_agent.workspace import Workspace

if TYPE_CHECKING:
    from coding_agent.checkpoints import CheckpointManager

_SKIP = {
    ".git",
    ".venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    ".tox",
    ".cache",
    "build",
    "dist",
    "target",
}
_READ_BYTES = 64 * 1024
_READ_LINES = 400
_BINARY_CONTROL = re.compile(rb"[\x00-\x08\x0e-\x1f\x7f]")
_EDIT_RESULT_LIMIT = 64 * 1024
_REPLACE_LOCK = Lock()


def _scan(directory: Path, depth: int) -> Iterator[Path]:
    with os.scandir(directory) as scan:
        entries = sorted(scan, key=lambda entry: entry.name)
    for entry in entries:
        path = Path(entry.path)
        if (
            path.parent.name.casefold() == ".coding-agent"
            and entry.name.casefold() == "state"
        ):
            continue
        if entry.name.casefold() in _SKIP or entry.is_symlink() or path.is_junction():
            continue
        if entry.is_file(follow_symlinks=False):
            yield path
        elif depth > 1 and entry.is_dir(follow_symlinks=False):
            yield from _scan(path, depth - 1)


def _discover(workspace: Workspace, directory: Path, depth: int) -> Iterator[Path]:
    if any(
        part.casefold() in _SKIP for part in directory.relative_to(workspace.root).parts
    ):
        return
    try:
        result = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
            cwd=directory,
            check=False,
            capture_output=True,
            timeout=15,
        )
    except FileNotFoundError:
        result = None
    if result is None or result.returncode:
        yield from _scan(directory, depth)
        return
    for name in result.stdout.splitlines():
        # Git C-quotes non-ASCII bytes, quotes, backslashes, and controls.
        if name.startswith(b'"'):
            name = ast.literal_eval("b" + name.decode("ascii", "backslashreplace"))
        relative = Path(name.decode("utf-8"))
        if len(relative.parts) > depth or any(
            part.casefold() in _SKIP for part in relative.parts
        ):
            continue
        path = directory / relative
        try:
            resolved = workspace.resolve(str(path.relative_to(workspace.root)))
        except ValueError:
            continue
        if resolved.is_file():
            yield path


def list_files(workspace: Workspace, input: ListFilesInput) -> ToolResult:
    try:
        directory = workspace.resolve(input.path)
        if not directory.is_dir():
            return ToolResult("Expected a directory.", is_error=True)
        paths = _discover(workspace, directory, input.max_depth)
        names = [
            p.relative_to(workspace.root).as_posix()
            for p in islice(paths, input.max_results + 1)
        ]
        if len(names) > input.max_results:
            names[-1] = "[truncated]"
        return ToolResult("\n".join(names))
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        return ToolResult(str(exc), is_error=True)


def read_file(workspace: Workspace, input: ReadFileInput) -> ToolResult:
    try:
        path = workspace.resolve(input.path)
        if not path.is_file():
            return ToolResult("Expected a regular file.", is_error=True)
        with path.open("rb") as stream:
            return _read_text(stream, input)
    except (OSError, ValueError) as exc:
        return ToolResult(str(exc), is_error=True)


def _read_text(stream: io.BufferedReader, input: ReadFileInput) -> ToolResult:
    digest = hashlib.sha256()
    decoder = io.IncrementalNewlineDecoder(
        codecs.getincrementaldecoder("utf-8")(), True
    )
    output = bytearray()
    number = 1
    at_start = True
    truncated = False
    # Always consume the entire file for its byte hash, UTF-8 check, and line count.
    while True:
        block = stream.read(_READ_BYTES)
        if _BINARY_CONTROL.search(block):
            return ToolResult("Binary file.", is_error=True)
        digest.update(block)
        try:
            text = decoder.decode(block, final=not block)
        except UnicodeDecodeError:
            return ToolResult("Binary or non-UTF-8 file.", is_error=True)
        pieces = text.split("\n")
        for index, piece in enumerate(pieces):
            newline = index < len(pieces) - 1
            if not piece and not newline:
                continue
            if number >= input.start_line and (
                input.end_line is None or number <= input.end_line
            ):
                if number - input.start_line >= _READ_LINES:
                    truncated = True
                else:
                    prefix = f"{number}: " if at_start else ""
                    data = (prefix + piece + ("\n" if newline else "")).encode()
                    space = _READ_BYTES - len(output)
                    output.extend(data[:space])
                    truncated |= len(data) > space
            at_start = newline
            number += newline
        if not block:
            break
    total = number - int(at_start)
    header = f"Total lines: {total}\nSHA-256: {digest.hexdigest()}\n"
    space = _READ_BYTES - len(header.encode()) - len("Truncated: false\n")
    truncated |= len(output) > space
    marker = f"Truncated: {str(truncated).lower()}\n"
    return ToolResult(header + marker + output[:space].decode("utf-8", errors="ignore"))


def edit_file(
    workspace: Workspace,
    input: EditFileInput,
    *,
    checkpoints: CheckpointManager | None = None,
) -> ToolResult:
    from coding_agent.checkpoints import CheckpointError
    from coding_agent.sessions import sync_directory

    changed: tuple[str, ...] = ()
    try:
        path = workspace.resolve(input.path, for_write=True)
        source = _edit_source(path)
        if source is None:
            if input.old_text or "expected_sha256" in input.model_fields_set:
                return ToolResult(
                    "Creation requires empty old_text and an omitted expected_sha256.",
                    is_error=True,
                )
            old_text = ""
            new_text = input.new_text
        else:
            original, _ = source
            if input.expected_sha256 is None:
                return ToolResult(
                    "Existing files require expected_sha256 from read_file.",
                    is_error=True,
                )
            if hashlib.sha256(original).hexdigest() != input.expected_sha256.lower():
                return ToolResult(
                    "File changed. Re-read the file and retry.", is_error=True
                )
            if _BINARY_CONTROL.search(original):
                return ToolResult("Binary file.", is_error=True)
            old_text = original.decode("utf-8")
            start = old_text.find(input.old_text)
            if start < 0:
                return ToolResult(
                    f"No exact match. File excerpt:\n{old_text[:240]}", is_error=True
                )
            if old_text.find(input.old_text, start + 1) >= 0:
                excerpt_start = max(0, start - 80)
                excerpt = old_text[excerpt_start : excerpt_start + 240]
                return ToolResult(
                    f"Multiple exact matches. File excerpt:\n{excerpt}", is_error=True
                )
            end = start + len(input.old_text)
            new_text = old_text[:start] + input.new_text + old_text[end:]

        candidate = new_text.encode("utf-8")
        relative = path.relative_to(workspace.root).as_posix()
        if source is None and not candidate:
            # An empty creation has no line changes, so use Git's creation header.
            diff = f"diff --git a/{relative} b/{relative}\nnew file mode 100644\n"
        else:
            before = "/dev/null" if source is None else f"a/{relative}"
            diff = _edit_diff(old_text, new_text, before, f"b/{relative}")
        digest = hashlib.sha256(candidate).hexdigest()

        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(candidate)
                stream.flush()
                os.fsync(stream.fileno())
            with _REPLACE_LOCK:
                # Recheck after staging while excluding other replacements in this process.
                if (
                    workspace.resolve(input.path, for_write=True) != path
                    or _edit_source(path) != source
                ):
                    return ToolResult(
                        "File changed. Re-read the file and retry.", is_error=True
                    )
                if source is not None and os.name != "nt":
                    temporary.chmod(source[1])
                if checkpoints is not None:
                    checkpoints.before_edit(relative, expected_after=candidate)
                    try:
                        valid = (
                            workspace.resolve(input.path, for_write=True) == path
                            and _edit_source(path) == source
                        )
                    except (OSError, ValueError):
                        valid = False
                    if not valid:
                        checkpoints.cancel_edit(relative)
                        return ToolResult(
                            "File changed during checkpoint creation. Re-read and retry.",
                            is_error=True,
                        )
                os.replace(temporary, path)
                temporary = None
                changed = (relative,)
                sync_directory(path.parent)
                if checkpoints is not None:
                    checkpoints.after_edit(relative)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        output, _ = truncate_utf8_for_model(
            f"SHA-256: {digest}\n{diff}", _EDIT_RESULT_LIMIT
        )
        return ToolResult(output, changed_files=(relative,))
    except (OSError, ValueError, CheckpointError) as exc:
        return ToolResult(str(exc), is_error=True, changed_files=changed)


def _edit_source(path: Path) -> tuple[bytes, int] | None:
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(mode):
        raise ValueError("Expected a regular file.")
    return path.read_bytes(), stat.S_IMODE(mode)


def _edit_diff(old_text: str, new_text: str, before: str, after: str) -> str:
    lines = difflib.unified_diff(
        io.StringIO(old_text).readlines(),
        io.StringIO(new_text).readlines(),
        before,
        after,
    )
    return "".join(
        line if line.endswith("\n") else f"{line}\n\\ No newline at end of file\n"
        for line in lines
    )
