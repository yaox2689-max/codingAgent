import argparse
import asyncio
import os
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import NoReturn, TextIO

from rich.console import Console

from coding_agent.agent import AgentResult, CodingAgent, ToolCall, ToolResult
from coding_agent.deepseek import DeepSeekClient, DeepSeekError
from coding_agent.permissions import ApprovalRequest, PermissionPolicy
from coding_agent.prompts import development_prompt, review_prompt
from coding_agent.tools import LocalTools, tool_definitions
from coding_agent.workspace import Workspace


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

    async def write_text(self, text: str) -> None:
        self.console.print(text, markup=False)

    async def show_tool_call(self, call: ToolCall) -> None:
        self.console.print(f"\n→ {call.name} {call.arguments_json}", markup=False)

    async def show_tool_result(self, result: ToolResult) -> None:
        prefix = "tool error" if result.is_error else "tool result"
        self.console.print(f"← {prefix}: {result.content}", markup=False)

    async def approve(self, request: ApprovalRequest) -> bool:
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
        "--model", default="deepseek-flash", help="DeepSeek model to use"
    )
    run.add_argument(
        "--max-steps", type=int, default=30, help="Maximum number of model steps"
    )

    review = commands.add_parser("review", help="Review changes in the Git repository")
    scope = review.add_mutually_exclusive_group()
    scope.add_argument("--staged", action="store_true", help="Review staged changes")
    scope.add_argument(
        "--base", metavar="REF", help="Review commits from the merge base"
    )

    return parser


async def async_main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "review":
        return await _review_command(args)
    return await _run_command(args)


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
        diff = _git_text(
            workspace,
            "diff",
            "--no-ext-diff",
            "--no-color",
            f"{merge_base}..HEAD",
            "--",
            ".",
        )
        label = (
            f"Committed changes from merge-base {merge_base} to HEAD. "
            "Working-tree changes are excluded."
        )
    elif staged:
        diff = _git_text(
            workspace,
            "diff",
            "--cached",
            "--no-ext-diff",
            "--no-color",
            "HEAD",
            "--",
            ".",
        )
        label = "Staged changes from HEAD to the index."
    else:
        diff = _git_text(
            workspace,
            "diff",
            "--no-ext-diff",
            "--no-color",
            "HEAD",
            "--",
            ".",
        )
        untracked = _untracked_text_diff(workspace)
        diff = diff + ("\n" if diff and untracked else "") + untracked
        label = (
            "Staged and unstaged tracked changes relative to HEAD, plus unignored "
            "untracked UTF-8 text files."
        )

    return f"{label}\n\n{diff or '(no changes in the selected scope)'}"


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


def _git_bytes(workspace: Workspace, *arguments: str) -> bytes:
    try:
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
            capture_output=True,
            timeout=15,
        )
    except OSError as exc:
        raise RuntimeError(f"Could not run Git: {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("Git review scope collection timed out.") from exc
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace").strip()[:2000]
        raise RuntimeError(detail or "Git review scope collection failed.")
    return result.stdout


def _git_text(workspace: Workspace, *arguments: str) -> str:
    return _git_bytes(workspace, *arguments).decode("utf-8", "replace")


def _untracked_text_diff(workspace: Workspace) -> str:
    names = _git_bytes(
        workspace, "ls-files", "--others", "--exclude-standard", "-z", "--", "."
    )
    patches: list[str] = []
    for encoded_name in names.split(b"\0"):
        if not encoded_name:
            continue
        relative = encoded_name.decode("utf-8", "replace")
        try:
            path = workspace.resolve(relative)
            data = path.read_bytes()
            if not path.is_file() or b"\0" in data:
                continue
            text = data.decode("utf-8")
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        patches.append(_new_file_patch(relative.replace("\\", "/"), text))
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


async def _run_command(args: argparse.Namespace) -> int:
    api_key = os.environ.get("DEEPSEEK_API_KEY")
    if not api_key:
        print("DEEPSEEK_API_KEY is required.", file=sys.stderr)
        return 2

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
    model = DeepSeekClient(api_key=api_key, model=args.model)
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
    except DeepSeekError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except asyncio.CancelledError:
        print("Cancelled.", file=sys.stderr)
        return 130
    return _exit_code(result, sys.stderr)


async def _review_command(args: argparse.Namespace) -> int:
    api_key = os.environ.get("DEEPSEEK_API_KEY")
    if not api_key:
        print("DEEPSEEK_API_KEY is required.", file=sys.stderr)
        return 2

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
    model = DeepSeekClient(api_key=api_key, model="deepseek-flash")
    local_tools = LocalTools(workspace, policy, io, allow_edit=False)
    agent = CodingAgent(
        model,
        io,
        tool_definitions(include_edit=False),
        local_tools.execute,
        max_steps=30,
    )
    try:
        result = await agent.run(
            "Review the selected changes and report only actionable findings.",
            review_prompt(diff_scope),
            workspace_summary=workspace.summary(),
        )
    except DeepSeekError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except asyncio.CancelledError:
        print("Cancelled.", file=sys.stderr)
        return 130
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
