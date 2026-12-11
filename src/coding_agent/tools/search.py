import asyncio
import re
import shutil
import subprocess
import sys
from collections.abc import AsyncIterator, Callable, Iterable, Iterator
from fnmatch import fnmatchcase
from itertools import islice
from pathlib import Path

from coding_agent.agent import ToolResult
from coding_agent.context import truncate_for_model
from coding_agent.permissions import is_sensitive_path
from coding_agent.tools import SearchTextInput
from coding_agent.tools.files import _BINARY_CONTROL, _SKIP, _discover
from coding_agent.workspace import Workspace

_MAX_OUTPUT_BYTES = 64 * 1024
_MAX_MATCH_COLUMNS = 4096
_TRUNCATED = b"[truncated]"
_BINARY_DIAGNOSTIC = re.compile(
    rb'.*: binary file matches \(found "\\0" byte around offset \d+\)\r?\n'
)


class _BinaryFileError(ValueError):
    pass


async def search_text(
    workspace: Workspace,
    input: SearchTextInput,
    *,
    include_sensitive: bool = False,
    allow_file: Callable[[Path], bool] | None = None,
) -> ToolResult:
    try:
        path = workspace.resolve(input.path)
        relative = path.relative_to(workspace.root)
        if any(part.casefold() in _SKIP for part in relative.parts):
            return ToolResult("")
        if path.is_file():
            if not include_sensitive and is_sensitive_path(Path(input.path)):
                return ToolResult("")
            if not await asyncio.to_thread(
                lambda: path in _discover(workspace, path.parent, 1)
            ):
                return ToolResult("")
        elif not path.is_dir():
            return ToolResult("Expected an existing file or directory.", is_error=True)
        else:
            # Approval for an explicit file never expands to a recursive search.
            include_sensitive = False

        rg = shutil.which("rg")
        if rg is not None and allow_file is None:
            try:
                return await _search_rg(
                    rg, workspace, relative, input, include_sensitive
                )
            except FileNotFoundError:
                pass  # The executable may have disappeared since discovery.
        return await asyncio.to_thread(
            _search_python, workspace, path, input, include_sensitive, allow_file
        )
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
    executable: str,
    workspace: Workspace,
    path: Path,
    input: SearchTextInput,
    include_sensitive: bool,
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
    previous_path: Path | None = None
    eligible = False
    try:
        async for relative, location in _rg_matches(process.stdout):
            if relative != previous_path:
                previous_path = relative
                eligible = _matches_glob(
                    relative, input.glob
                ) and await asyncio.to_thread(
                    _is_text_file,
                    workspace,
                    relative,
                    include_sensitive and relative == path,
                )
            if not eligible:
                continue
            matches.append(f"{relative.as_posix()}:{location}")
            if len(matches) > input.max_results:
                break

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


async def _rg_matches(stream: asyncio.StreamReader) -> AsyncIterator[tuple[Path, str]]:
    filename = bytearray()
    while line := await stream.readline():
        name, separator, location = line.partition(b"\0")
        if not separator and _BINARY_DIAGNOSTIC.fullmatch(line):
            filename.clear()
            continue
        filename.extend(name)
        if not separator:
            # The NUL separator allows otherwise-valid paths containing newlines.
            if len(filename) > _MAX_OUTPUT_BYTES:
                raise ValueError("Malformed ripgrep result.")
            continue
        try:
            relative = Path(filename.decode("utf-8"))
        except UnicodeDecodeError:
            filename.clear()
            continue
        filename.clear()
        text = location.removesuffix(b"\n").removesuffix(b"\r")
        yield relative, text.decode("utf-8", "replace")
    if filename:
        raise ValueError("Malformed ripgrep result.")


async def _read_errors(stream: asyncio.StreamReader) -> str:
    captured = bytearray()
    while chunk := await stream.read(4096):
        captured.extend(chunk[: 4096 - len(captured)])
    return captured.decode("utf-8", errors="replace").strip()


def _search_python(
    workspace: Workspace,
    path: Path,
    input: SearchTextInput,
    include_sensitive: bool,
    allow_file: Callable[[Path], bool] | None = None,
) -> ToolResult:
    try:
        pattern = re.compile(input.pattern)
    except (re.error, OverflowError, RecursionError) as exc:
        return ToolResult(f"Invalid regex: {exc}", is_error=True)
    paths = (path,) if path.is_file() else _discover(workspace, path, sys.maxsize)
    if allow_file is not None:
        paths = (candidate for candidate in paths if allow_file(candidate))
    matches = _python_matches(
        workspace, paths, pattern, input, path if include_sensitive else None
    )
    return _render(list(islice(matches, input.max_results + 1)), input.max_results)


def _python_matches(
    workspace: Workspace,
    paths: Iterable[Path],
    pattern: re.Pattern[str],
    input: SearchTextInput,
    approved_path: Path | None,
) -> Iterator[str]:
    for path in paths:
        relative = path.relative_to(workspace.root)
        if not _matches_glob(relative, input.glob):
            continue
        if path.is_symlink() or path.is_junction():
            continue
        resolved = _searchable_path(
            workspace, relative, include_sensitive=path == approved_path
        )
        if resolved is None:
            continue
        matches: list[str] = []
        try:
            for number, text in enumerate(_text_lines(resolved), start=1):
                if len(matches) <= input.max_results and pattern.search(text):
                    excerpt, _ = truncate_for_model(text, _MAX_MATCH_COLUMNS)
                    excerpt = excerpt.replace("\n", " ")
                    matches.append(f"{relative.as_posix()}:{number}:{excerpt}")
        except (UnicodeDecodeError, _BinaryFileError):
            continue
        yield from matches


def _searchable_path(
    workspace: Workspace, relative: Path, *, include_sensitive: bool
) -> Path | None:
    try:
        path = workspace.resolve(relative.as_posix())
    except ValueError:
        return None
    if not include_sensitive and (
        is_sensitive_path(relative)
        or is_sensitive_path(path.relative_to(workspace.root))
    ):
        return None
    return path


def _is_text_file(
    workspace: Workspace, relative: Path, include_sensitive: bool
) -> bool:
    path = _searchable_path(workspace, relative, include_sensitive=include_sensitive)
    if path is None:
        return False
    try:
        for _ in _text_lines(path):
            pass
    except (UnicodeDecodeError, _BinaryFileError, FileNotFoundError, IsADirectoryError):
        return False
    return True


def _text_lines(path: Path) -> Iterator[str]:
    with path.open("rb") as source:
        for line in source:
            if _BINARY_CONTROL.search(line):
                raise _BinaryFileError
            yield line.decode("utf-8").removesuffix("\n").removesuffix("\r")
