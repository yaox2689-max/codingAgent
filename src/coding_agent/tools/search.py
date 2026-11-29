import asyncio
import re
import shutil
import subprocess
import sys
from collections.abc import Iterable, Iterator
from fnmatch import fnmatchcase
from itertools import islice
from pathlib import Path

from coding_agent.agent import ToolResult
from coding_agent.context import truncate_for_model
from coding_agent.tools import SearchTextInput
from coding_agent.tools.files import _BINARY_CONTROL, _SKIP, _discover
from coding_agent.workspace import Workspace

_MAX_OUTPUT_BYTES = 64 * 1024
_MAX_MATCH_COLUMNS = 4096
_TRUNCATED = b"[truncated]"


async def search_text(workspace: Workspace, input: SearchTextInput) -> ToolResult:
    try:
        path = workspace.resolve(input.path)
        relative = path.relative_to(workspace.root)
        if any(part.casefold() in _SKIP for part in relative.parts):
            return ToolResult("")
        if not (path.is_dir() or path.is_file()):
            return ToolResult("Expected an existing file or directory.", is_error=True)

        rg = shutil.which("rg")
        if rg is not None:
            try:
                return await _search_rg(rg, workspace, relative, input)
            except FileNotFoundError:
                pass  # The executable may have disappeared since discovery.
        return await asyncio.to_thread(_search_python, workspace, path, input)
    except re.error as exc:
        return ToolResult(f"Invalid regex: {exc}", is_error=True)
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        return ToolResult(str(exc), is_error=True)


def _matches_glob(path: Path, glob: str | None) -> bool:
    if glob is None:
        return True
    pattern = glob.removeprefix("!")
    value = path.as_posix() if "/" in pattern else path.name
    matched = fnmatchcase(value, pattern) or (
        pattern.startswith("**/") and fnmatchcase(value, pattern[3:])
    )
    return matched != glob.startswith("!")


def _render(matches: list[str], limit: int) -> ToolResult:
    output = bytearray()
    for index, match in enumerate(matches):
        line = match.encode("utf-8") + b"\n"
        remaining = len(matches) - index - 1
        trailing = len(_TRUNCATED) if remaining else -1
        if index == limit or len(output) + len(line) + trailing > _MAX_OUTPUT_BYTES:
            output.extend(_TRUNCATED)
            return ToolResult(output.decode("utf-8"))
        output.extend(line)
    return ToolResult(output.decode("utf-8").removesuffix("\n"))


async def _search_rg(
    executable: str, workspace: Workspace, path: Path, input: SearchTextInput
) -> ToolResult:
    exclusions = [arg for name in sorted(_SKIP) for arg in ("--iglob", f"!**/{name}")]
    process = await asyncio.create_subprocess_exec(
        executable,
        "--no-config",
        "--hidden",
        "--no-follow",
        "--sort=path",
        "--color=never",
        "--with-filename",
        "--no-heading",
        "--line-number",
        "--path-separator=/",
        "--null",
        "--crlf",
        "--max-columns",
        str(_MAX_MATCH_COLUMNS),
        "--max-columns-preview",
        "--max-count",
        str(input.max_results + 1),
        *exclusions,
        "-e",
        input.pattern,
        "--",
        str(path),
        cwd=workspace.root,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    assert process.stdout is not None and process.stderr is not None
    errors = asyncio.create_task(_read_errors(process.stderr))
    matches: list[str] = []
    try:
        while len(matches) <= input.max_results:
            try:
                name = await process.stdout.readuntil(b"\0")
            except asyncio.IncompleteReadError as exc:
                if exc.partial:
                    return ToolResult("Malformed ripgrep result.", is_error=True)
                break
            line = await process.stdout.readline()
            relative = Path(name[:-1].decode("utf-8", errors="replace"))
            if _matches_glob(relative, input.glob):
                location = line.removesuffix(b"\n").removesuffix(b"\r")
                matches.append(
                    f"{relative.as_posix()}:{location.decode('utf-8', 'replace')}"
                )

        if len(matches) <= input.max_results:
            exit_code = await process.wait()
            error = await errors
            if exit_code not in (0, 1):
                return ToolResult(
                    error or f"ripgrep exited with code {exit_code}.", is_error=True
                )
    finally:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
        # Drain any unread output so Windows can close the pipe and reap the child.
        await process.stdout.read()
        await errors
        await process.wait()

    return _render(matches, input.max_results)


async def _read_errors(stream: asyncio.StreamReader) -> str:
    captured = bytearray()
    while chunk := await stream.read(4096):
        captured.extend(chunk[: 4096 - len(captured)])
    return captured.decode("utf-8", errors="replace").strip()


def _search_python(
    workspace: Workspace, path: Path, input: SearchTextInput
) -> ToolResult:
    pattern = re.compile(input.pattern)
    paths = (path,) if path.is_file() else _discover(workspace, path, sys.maxsize)
    matches = _python_matches(workspace, paths, pattern, input)
    return _render(list(islice(matches, input.max_results + 1)), input.max_results)


def _python_matches(
    workspace: Workspace,
    paths: Iterable[Path],
    pattern: re.Pattern[str],
    input: SearchTextInput,
) -> Iterator[str]:
    for path in paths:
        relative = path.relative_to(workspace.root)
        if not _matches_glob(relative, input.glob):
            continue
        if path.is_symlink() or path.is_junction():
            continue
        matches: list[str] = []
        try:
            with path.open("rb") as source:
                for number, line in enumerate(source, start=1):
                    if _BINARY_CONTROL.search(line):
                        break
                    text = line.decode("utf-8").removesuffix("\n").removesuffix("\r")
                    if len(matches) <= input.max_results and pattern.search(text):
                        excerpt, _ = truncate_for_model(text, _MAX_MATCH_COLUMNS)
                        excerpt = excerpt.replace("\n", " ")
                        matches.append(f"{relative.as_posix()}:{number}:{excerpt}")
                else:
                    yield from matches
        except UnicodeDecodeError:
            continue
