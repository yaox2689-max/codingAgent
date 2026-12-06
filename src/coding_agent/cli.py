import argparse
import asyncio
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import NoReturn, TextIO

from rich.console import Console

from coding_agent.agent import AgentResult, ChatModel, CodingAgent, ToolCall, ToolResult
from coding_agent.context import truncate_utf8_for_model
from coding_agent.deepseek import DeepSeekClient
from coding_agent.openai_compatible import ModelProviderError, OpenAICompatibleClient
from coding_agent.permissions import (
    ApprovalRequest,
    PermissionPolicy,
    is_sensitive_path,
)
from coding_agent.prompts import development_prompt, review_prompt
from coding_agent.providers import (
    PROVIDER_NAMES,
    ModelConfig,
    ModelConfigError,
    resolve_model_config,
)
from coding_agent.tools import LocalTools, tool_definitions
from coding_agent.workspace import Workspace

_REVIEW_SCOPE_LIMIT = 128 * 1024
_REVIEW_DIFF_LIMIT = 112 * 1024


class TerminalIO:
    def __init__(
        self,
        policy: PermissionPolicy,
        *,
        console: Console | None = None,
        input_fn: Callable[[str], str] | None = None,
    ) -> None:
        self.policy = policy
        self.console = console or Console()
        self.input_fn = input_fn or input
        self._line_open = False

    async def write_text(self, text: str) -> None:
        self.console.print(text, end="", markup=False)
        self._line_open = bool(text) and not text.endswith(("\n", "\r"))

    def finish_output(self) -> None:
        if self._line_open:
            self.console.print()
            self._line_open = False

    def _finish_before_status(self) -> None:
        self.finish_output()

    async def show_tool_call(self, call: ToolCall) -> None:
        self._finish_before_status()
        self.console.print(f"→ {call.name} {call.arguments_json}", markup=False)

    async def show_tool_result(self, result: ToolResult) -> None:
        self._finish_before_status()
        prefix = "tool error" if result.is_error else "tool result"
        self.console.print(f"← {prefix}: {result.content}", markup=False)

    async def approve(self, request: ApprovalRequest) -> bool:
        self._finish_before_status()
        self.console.print(request.description, markup=False)
        choices = "[y/N/a]" if request.can_remember else "[y/N]"
        answer = self.input_fn(f"Approve {choices}: ").strip().casefold()
        if answer == "a" and request.can_remember:
            self.policy.remember_all_edits()
            return True
        return answer in {"y", "yes"}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="coding-agent")
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser("run", help="Run a coding task")
    run.add_argument("prompt", nargs="?", help="Coding task to run")
    run.add_argument("--auto", action="store_true", help="Enable automatic approvals")
    run.add_argument(
        "--max-steps", type=int, default=30, help="Maximum number of model steps"
    )

    review = commands.add_parser("review", help="Review changes in the Git repository")
    scope = review.add_mutually_exclusive_group()
    scope.add_argument("--staged", action="store_true", help="Review staged changes")
    scope.add_argument(
        "--base", metavar="REF", help="Review commits from the merge base"
    )

    for command in (run, review):
        command.add_argument(
            "--provider",
            choices=PROVIDER_NAMES,
            help="Model provider (default: deepseek)",
        )
        command.add_argument("--model", help="Model ID accepted by the provider")
        command.add_argument(
            "--base-url", help="API base URL for openai-compatible or ollama"
        )
    return parser


async def async_main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        config = resolve_model_config(args.provider, args.model, args.base_url)
    except ModelConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    if args.command == "review":
        return await _review_command(args, config)
    return await _run_command(args, config)


def _model_client(config: ModelConfig) -> ChatModel:
    if config.provider == "deepseek":
        return DeepSeekClient(api_key=config.api_key, model=config.model)
    return OpenAICompatibleClient(
        api_key=config.api_key, model=config.model, base_url=config.base_url
    )


def collect_review_scope(
    workspace: Workspace, *, staged: bool, base: str | None
) -> str:
    if not _inside_git_worktree(workspace):
        return (
            "No Git repository was found. Review the whole workspace using the "
            "available read and search tools; no diff is available."
        )

    if base is not None:
        merge_base = _git_text(workspace, "merge-base", "--", base, "HEAD").strip()
        if not merge_base:
            raise RuntimeError(f"Git could not find a merge base for {base!r}.")
        diff_arguments = (
            "diff",
            "--no-ext-diff",
            "--no-color",
            f"{merge_base}..HEAD",
        )
        tracked, sensitive_tracked = _git_paths(workspace, *diff_arguments)
        label = (
            f"Committed changes from merge-base {merge_base} to HEAD. "
            "Working-tree changes are excluded. Workspace tools are disabled so "
            "follow-up evidence cannot come from a different version."
        )
    elif staged:
        diff_arguments = (
            "diff",
            "--cached",
            "--no-ext-diff",
            "--no-color",
            "HEAD",
        )
        tracked, sensitive_tracked = _git_paths(workspace, *diff_arguments)
        label = (
            "Staged changes from HEAD to the index. Workspace tools are disabled so "
            "follow-up evidence cannot come from the dirty worktree."
        )
    else:
        diff_arguments = (
            "diff",
            "--no-ext-diff",
            "--no-color",
            "HEAD",
        )
        tracked, sensitive_tracked = _git_paths(workspace, *diff_arguments)
        label = (
            "Staged and unstaged tracked changes relative to HEAD, plus unignored "
            "untracked UTF-8 text files."
        )

    protected = set(sensitive_tracked)
    safe_tracked = [path for path in tracked if path not in protected]
    diff = (
        _git_text(
            workspace,
            *diff_arguments,
            "--",
            *safe_tracked,
            max_output_bytes=_REVIEW_DIFF_LIMIT,
        )
        if safe_tracked
        else ""
    )
    sensitive = list(sensitive_tracked)
    all_paths = list(tracked)
    if base is None and not staged:
        untracked_names = _untracked_names(workspace)
        safe_untracked, sensitive_untracked = _partition_sensitive(untracked_names)
        untracked = _untracked_text_diff(workspace, safe_untracked)
        diff = diff + ("\n" if diff and untracked else "") + untracked
        sensitive.extend(sensitive_untracked)
        all_paths.extend(untracked_names)

    files = ", ".join(all_paths[:100]) or "(none)"
    if len(all_paths) > 100:
        files += ", …"
    redaction = ""
    if sensitive:
        redaction = (
            "\nSensitive paths omitted from the initial provider request: "
            + ", ".join(sensitive[:50])
            + ". The model may request them through read_file, which requires approval."
        )
    scope = (
        f"{label}\nFiles in selected scope: {files}{redaction}\n\n"
        f"{diff or '(no non-sensitive changes in the selected scope)'}"
    )
    return truncate_utf8_for_model(scope, _REVIEW_SCOPE_LIMIT)[0]


def _inside_git_worktree(workspace: Workspace) -> bool:
    try:
        result = subprocess.run(
            [
                "git",
                "--no-optional-locks",
                "-c",
                "core.fsmonitor=false",
                "rev-parse",
                "--is-inside-work-tree",
            ],
            cwd=workspace.root,
            check=False,
            capture_output=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and result.stdout.strip() == b"true"


def _git_bytes(
    workspace: Workspace, *arguments: str, max_output_bytes: int | None = None
) -> bytes:
    try:
        with tempfile.TemporaryFile() as output:
            result = subprocess.run(
                [
                    "git",
                    "--no-optional-locks",
                    "-c",
                    "core.fsmonitor=false",
                    *arguments,
                ],
                cwd=workspace.root,
                check=False,
                stdout=output,
                stderr=subprocess.PIPE,
                timeout=15,
            )
            if result.returncode != 0:
                detail = result.stderr.decode("utf-8", "replace").strip()[:2000]
                raise RuntimeError(detail or "Git review scope collection failed.")
            size = output.tell()
            output.seek(0)
            if max_output_bytes is None or size <= max_output_bytes:
                return output.read()
            marker = f"\n[… {size - max_output_bytes} bytes omitted …]\n".encode()
            retained = max_output_bytes - len(marker)
            head = retained // 2
            tail = retained - head
            prefix = output.read(head)
            output.seek(size - tail)
            return prefix + marker + output.read(tail)
    except OSError as exc:
        raise RuntimeError(f"Could not run Git: {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("Git review scope collection timed out.") from exc


def _git_text(
    workspace: Workspace, *arguments: str, max_output_bytes: int | None = None
) -> str:
    return _git_bytes(
        workspace, *arguments, max_output_bytes=max_output_bytes
    ).decode("utf-8", "replace")


def _git_paths(
    workspace: Workspace, *diff_arguments: str
) -> tuple[list[str], list[str]]:
    raw = _git_bytes(workspace, *diff_arguments, "--name-status", "-z", "--", ".")
    tokens = raw.split(b"\0")
    paths: list[str] = []
    sensitive: list[str] = []
    index = 0
    while index < len(tokens) and tokens[index]:
        status = tokens[index].decode("ascii", "replace")
        index += 1
        count = 2 if status.startswith(("R", "C")) else 1
        group = [
            tokens[position].decode("utf-8", "replace").replace("\\", "/")
            for position in range(index, min(index + count, len(tokens)))
            if tokens[position]
        ]
        index += count
        paths.extend(group)
        if any(is_sensitive_path(Path(path)) for path in group):
            sensitive.extend(group)
    return paths, sensitive


def _untracked_names(workspace: Workspace) -> list[str]:
    names = _git_bytes(
        workspace, "ls-files", "--others", "--exclude-standard", "-z", "--", "."
    )
    return [
        name.decode("utf-8", "replace").replace("\\", "/")
        for name in names.split(b"\0")
        if name
    ]


def _partition_sensitive(paths: Sequence[str]) -> tuple[list[str], list[str]]:
    safe: list[str] = []
    sensitive: list[str] = []
    for path in paths:
        (sensitive if is_sensitive_path(Path(path)) else safe).append(path)
    return safe, sensitive


def _untracked_text_diff(workspace: Workspace, names: Sequence[str]) -> str:
    patches: list[str] = []
    remaining = _REVIEW_DIFF_LIMIT
    for relative in names:
        if remaining <= 0:
            break
        try:
            path = workspace.resolve(relative)
            with path.open("rb") as stream:
                data = stream.read(min(remaining, 64 * 1024) + 1)
            if not path.is_file() or b"\0" in data:
                continue
            text = data.decode("utf-8")
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        patch, _ = truncate_utf8_for_model(
            _new_file_patch(relative.replace("\\", "/"), text), remaining
        )
        patches.append(patch)
        remaining -= len(patch.encode("utf-8"))
    return "\n".join(patches)


def _new_file_patch(relative: str, text: str) -> str:
    lines = text.splitlines(keepends=True)
    patch = (
        f"diff --git a/{relative} b/{relative}\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        f"+++ b/{relative}\n"
    )
    if not lines:
        return patch
    patch += f"@@ -0,0 +1,{len(lines)} @@\n"
    for line in lines:
        patch += "+" + line
        if not line.endswith(("\n", "\r")):
            patch += "\n\\ No newline at end of file\n"
    return patch


async def _run_command(args: argparse.Namespace, config: ModelConfig) -> int:
    task = args.prompt
    if task is None:
        try:
            task = input("Task: ").strip()
        except EOFError:
            task = ""
    if not task:
        print("A non-empty coding task is required.", file=sys.stderr)
        return 2

    workspace = Workspace(Path.cwd())
    policy = PermissionPolicy(auto=args.auto)
    io = TerminalIO(policy)
    if args.auto:
        io.console.print(
            "Warning: --auto allows model-requested writes and shell commands "
            "with your current user permissions.",
            style="bold yellow",
            markup=False,
        )
    model = _model_client(config)
    local_tools = LocalTools(workspace, policy, io, allow_edit=True)
    agent = CodingAgent(
        model,
        io,
        tool_definitions(include_edit=True),
        local_tools.execute,
        max_steps=args.max_steps,
    )
    try:
        result = await agent.run(
            task,
            development_prompt(),
            workspace_summary=workspace.summary(),
        )
    except ModelProviderError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except asyncio.CancelledError:
        print("Cancelled.", file=sys.stderr)
        return 130
    finally:
        io.finish_output()
    return _exit_code(result, sys.stderr)


async def _review_command(args: argparse.Namespace, config: ModelConfig) -> int:
    workspace = Workspace(Path.cwd())
    try:
        diff_scope = await asyncio.to_thread(
            collect_review_scope,
            workspace,
            staged=args.staged,
            base=args.base,
        )
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    policy = PermissionPolicy()
    io = TerminalIO(policy)
    model = _model_client(config)
    local_tools = LocalTools(workspace, policy, io, allow_edit=False)
    scoped = args.staged or args.base is not None

    async def execute_review_tool(call: ToolCall) -> ToolResult:
        if scoped:
            return ToolResult(
                "Workspace tools are disabled for staged and base review because "
                "the working tree may contain a different version.",
                is_error=True,
            )
        return await local_tools.execute(call)

    if scoped:
        diff_scope += (
            "\n\nWorkspace tools are disabled for this staged/base review. Treat the "
            "supplied Git diff as the authoritative version."
        )
    agent = CodingAgent(
        model,
        io,
        [] if scoped else tool_definitions(include_edit=False),
        execute_review_tool,
        max_steps=30,
    )
    try:
        result = await agent.run(
            "Review the selected changes and report only actionable findings.",
            review_prompt(diff_scope),
            workspace_summary=(
                f"Workspace: {workspace.root}\nReview uses an immutable Git scope."
                if scoped
                else workspace.summary()
            ),
        )
    except ModelProviderError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except asyncio.CancelledError:
        print("Cancelled.", file=sys.stderr)
        return 130
    finally:
        io.finish_output()
    return _exit_code(result, sys.stderr)


def _exit_code(result: AgentResult, error_stream: TextIO) -> int:
    if result.status == "verified":
        return 0
    if result.status == "unverified":
        print("The latest changes are unverified.", file=error_stream)
    else:
        print(result.text, file=error_stream)
    return 1


def main() -> NoReturn:
    try:
        code = asyncio.run(async_main())
    except KeyboardInterrupt:
        print("Cancelled.", file=sys.stderr)
        code = 130
    raise SystemExit(code)
