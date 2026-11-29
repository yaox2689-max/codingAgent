import ast
import codecs
import hashlib
import io
import os
import re
import subprocess
from collections.abc import Iterator
from itertools import islice
from pathlib import Path

from coding_agent.agent import ToolResult
from coding_agent.tools import ListFilesInput, ReadFileInput
from coding_agent.workspace import Workspace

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


def _scan(directory: Path, depth: int) -> Iterator[Path]:
    with os.scandir(directory) as scan:
        entries = sorted(scan, key=lambda entry: entry.name)
    for entry in entries:
        path = Path(entry.path)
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
