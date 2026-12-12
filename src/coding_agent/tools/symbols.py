"""Bounded Python AST navigation without importing project code."""

import ast
import hashlib
import json
import sys
from collections.abc import Callable
from dataclasses import asdict, dataclass
from functools import lru_cache
from itertools import islice
from pathlib import Path

from coding_agent.agent import ToolResult
from coding_agent.permissions import is_sensitive_path
from coding_agent.tools import FindSymbolsInput, GetFileOutlineInput
from coding_agent.tools.files import _discover
from coding_agent.workspace import Workspace

_FILE_LIMIT = 256 * 1024
_DISCOVERY_LIMIT = 1000
_SYMBOL_LIMIT = 1000


@dataclass(frozen=True)
class Symbol:
    name: str
    kind: str
    line: int
    end_line: int
    signature: str
    doc: str


class _SymbolVisitor(ast.NodeVisitor):
    def __init__(self) -> None:
        self.scope: list[str] = []
        self.symbols: list[Symbol] = []

    def _definition(
        self, node: ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef
    ) -> None:
        if len(self.symbols) >= _SYMBOL_LIMIT:
            return
        self.scope.append(node.name)
        if isinstance(node, ast.ClassDef):
            kind = "class"
            signature = f"class {node.name}({', '.join(ast.unparse(base) for base in node.bases)})"
        else:
            kind = (
                "async_function"
                if isinstance(node, ast.AsyncFunctionDef)
                else "function"
            )
            prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
            signature = f"{prefix} {node.name}({ast.unparse(node.args)})"
            if node.returns is not None:
                signature += " -> " + ast.unparse(node.returns)
        doc = (ast.get_docstring(node) or "").splitlines()
        self.symbols.append(
            Symbol(
                ".".join(self.scope),
                kind,
                node.lineno,
                node.end_lineno or node.lineno,
                signature[:300],
                doc[0][:200] if doc else "",
            )
        )
        self.generic_visit(node)
        self.scope.pop()

    visit_ClassDef = _definition
    visit_FunctionDef = _definition
    visit_AsyncFunctionDef = _definition


@lru_cache(maxsize=128)
def _parse(source: bytes) -> tuple[Symbol, ...]:
    visitor = _SymbolVisitor()
    visitor.visit(ast.parse(source))
    return tuple(visitor.symbols)


def _symbols(workspace: Workspace, path: Path) -> tuple[tuple[Symbol, ...], str]:
    relative = path.relative_to(workspace.root).as_posix()
    resolved = workspace.resolve(relative)
    if resolved.suffix.casefold() != ".py" or not resolved.is_file():
        raise ValueError("Expected a Python source file.")
    if path.is_symlink() or path.is_junction():
        raise ValueError("Linked Python source is excluded.")
    with resolved.open("rb") as stream:
        source = stream.read(_FILE_LIMIT + 1)
    if len(source) > _FILE_LIMIT:
        raise ValueError("Python source exceeds the 256 KiB analysis limit.")
    return _parse(source), hashlib.sha256(source).hexdigest()


def get_file_outline(workspace: Workspace, input: GetFileOutlineInput) -> ToolResult:
    try:
        path = workspace.resolve(input.path)
        symbols, digest = _symbols(workspace, path)
        return _render(
            {
                "path": input.path,
                "sha256": digest,
                "symbols": [asdict(symbol) for symbol in symbols],
                "truncated": len(symbols) >= _SYMBOL_LIMIT,
            }
        )
    except SyntaxError as exc:
        return ToolResult(
            f"Python syntax error at line {exc.lineno}: {exc.msg}", is_error=True
        )
    except (OSError, ValueError, RecursionError) as exc:
        return ToolResult(str(exc), is_error=True)


def find_symbols(
    workspace: Workspace, input: FindSymbolsInput, allow_file: Callable[[Path], bool]
) -> ToolResult:
    try:
        target = workspace.resolve(input.path)
        paths = (
            (target,) if target.is_file() else _discover(workspace, target, sys.maxsize)
        )
        matches = []
        matched_count = 0
        skipped = 0
        scanned = 0
        truncated = False
        query = input.query.casefold()
        for index, path in enumerate(islice(paths, _DISCOVERY_LIMIT + 1)):
            if index == _DISCOVERY_LIMIT:
                truncated = True
                break
            relative = path.relative_to(workspace.root).as_posix()
            if path.suffix.casefold() != ".py" or not allow_file(path):
                continue
            if not target.is_file() and is_sensitive_path(Path(relative)):
                continue
            scanned += 1
            try:
                symbols, _ = _symbols(workspace, path)
            except (OSError, ValueError, SyntaxError, RecursionError):
                skipped += 1
                continue
            truncated |= len(symbols) >= _SYMBOL_LIMIT
            for symbol in symbols:
                qualified = symbol.name.casefold()
                searchable = f"{relative} {symbol.name} {symbol.doc}".casefold()
                if query not in searchable:
                    continue
                score = (
                    100
                    if qualified == query or qualified.rsplit(".", 1)[-1] == query
                    else 10
                    if query in qualified
                    else 1
                )
                matched_count += 1
                matches.append((score, relative, symbol))
                matches.sort(key=lambda row: (-row[0], row[1], row[2].line))
                if len(matches) > input.max_results:
                    matches.pop()
        matches.sort(key=lambda row: (-row[0], row[1], row[2].line))
        return _render(
            {
                "symbols": [
                    dict(path=path, **asdict(symbol))
                    for _, path, symbol in matches[: input.max_results]
                ],
                "scanned_files": scanned,
                "skipped_files": skipped,
                "truncated": truncated or matched_count > input.max_results,
            }
        )
    except (OSError, ValueError) as exc:
        return ToolResult(str(exc), is_error=True)


def _render(value: dict) -> ToolResult:
    # Keep JSON valid while bounding the combined symbol payload.
    while (
        len(json.dumps(value, ensure_ascii=False).encode("utf-8")) > 48 * 1024
        and value["symbols"]
    ):
        value["symbols"].pop()
        value["truncated"] = True
    return ToolResult(json.dumps(value, ensure_ascii=False))
