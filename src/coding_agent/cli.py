import argparse
import asyncio
import json
import math
import os
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from contextlib import ExitStack
from datetime import datetime
from getpass import getpass
from pathlib import Path
from typing import NoReturn, TextIO, TypedDict

from rich.console import Console

from coding_agent.agent import (
    AgentResult,
    AgentState,
    ChatModel,
    CodingAgent,
    ToolCall,
    ToolResult,
)
from coding_agent.checkpoints import CheckpointError, CheckpointManager
from coding_agent.compaction import (
    ContextLimitError,
    compact_context,
    repair_interrupted_tools,
)
from coding_agent.configuration import ProjectContext, Settings, load_settings
from coding_agent.context import initial_messages, truncate_utf8_for_model
from coding_agent.deepseek import DeepSeekClient
from coding_agent.evaluation import CASE_IDS, evaluate
from coding_agent.extensions import ExtensionTools
from coding_agent.openai_compatible import ModelProviderError, OpenAICompatibleClient
from coding_agent.permissions import (
    ApprovalRequest,
    PermissionPolicy,
    is_sensitive_path,
)
from coding_agent.prompts import development_prompt, review_prompt
from coding_agent.providers import (
    PROVIDER_KEY_VARIABLES,
    PROVIDER_NAMES,
    ModelConfig,
    ModelConfigError,
    resolve_model_config,
)
from coding_agent.reporting import TaskReport
from coding_agent.sessions import SessionError, SessionStore, atomic_write
from coding_agent.telemetry import ModelBudgetExceeded, RunMetrics
from coding_agent.tools import LocalTools, ReadFileInput, tool_definitions
from coding_agent.user_config import config_path, load_profile, save_profile
from coding_agent.workspace import Workspace

_REVIEW_SCOPE_LIMIT = 128 * 1024
_REVIEW_DIFF_LIMIT = 112 * 1024


class _ClientOptions(TypedDict, total=False):
    max_output_tokens: int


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
    parser = argparse.ArgumentParser(
        prog="coding-agent",
        description="Start an interactive coding session in the current project directory. Default: chat.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser("run", help="Run a coding task")
    chat = commands.add_parser("chat", help="Start an interactive coding session")
    run.add_argument("prompt", nargs="?", help="Coding task, or - for UTF-8 stdin")
    run.add_argument(
        "--check",
        action="append",
        metavar="COMMAND",
        default=[],
        help="Require a final shell check to pass (repeatable, in order)",
    )
    chat.add_argument("prompt", nargs="?", help="Optional first task in the session")
    for command in (run, chat):
        command.add_argument(
            "--auto", action="store_true", help="Enable automatic approvals"
        )
        command.add_argument(
            "--max-steps", type=int, default=30, help="Maximum model steps per task"
        )
        command.add_argument(
            "--context-budget-chars",
            type=int,
            help="Context character budget (minimum 8000)",
        )
    chat.add_argument(
        "--resume",
        nargs="?",
        const="latest",
        metavar="ID",
        help="Resume a local session, or the most recent one",
    )
    commands.add_parser("sessions", help="List saved sessions in the current workspace")
    trace = commands.add_parser("trace", help="Inspect safe local session events")
    trace.add_argument("session_id", nargs="?", help="Session ID (default latest)")
    trace.add_argument("--limit", type=int, default=50, help="Recent events, 1 to 1000")

    review = commands.add_parser("review", help="Review changes in the Git repository")
    for command in (run, review):
        command.add_argument(
            "--output-format",
            choices=("text", "json", "jsonl"),
            default="text",
            help="JSON and JSONL are non-interactive and read-only unless run --auto",
        )
        command.add_argument(
            "--read-only",
            action="store_true",
            help="Disable edits, shell commands, hooks and MCP servers",
        )
    scope = review.add_mutually_exclusive_group()
    scope.add_argument("--staged", action="store_true", help="Review staged changes")
    scope.add_argument(
        "--base", metavar="REF", help="Review commits from the merge base"
    )

    evaluation = commands.add_parser(
        "evaluate", help="Run isolated task fixtures (offline by default)"
    )
    evaluation.add_argument("--case", choices=CASE_IDS, action="append", dest="cases")
    evaluation.add_argument(
        "--report", type=Path, help="Write a JSON evaluation report"
    )
    evaluation.add_argument("--max-steps", type=int, default=12)
    evaluation.add_argument("--timeout-seconds", type=float, default=60)

    configure = commands.add_parser(
        "configure", help="Save personal model configuration once"
    )
    configure.add_argument(
        "--from-env",
        action="store_true",
        help="Import credentials from the current environment without prompting",
    )

    for command in (run, chat, review, evaluation, configure):
        command.add_argument(
            "--provider",
            choices=PROVIDER_NAMES,
            help="Model provider (default deepseek, or the resumed provider)",
        )
        command.add_argument("--model", help="Model ID accepted by the provider")
        command.add_argument(
            "--base-url", help="API base URL for openai-compatible or ollama"
        )
        if command is configure:
            continue
        command.add_argument(
            "--max-model-calls",
            type=int,
            default=8 if command is evaluation else None,
            help="Model calls per task, including compaction and delegation",
        )
        command.add_argument(
            "--max-output-tokens", type=int, help="Provider output token cap per call"
        )

    return parser


async def async_main(argv: Sequence[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if not arguments or arguments[0] not in {
        "run",
        "chat",
        "sessions",
        "trace",
        "review",
        "evaluate",
        "configure",
        "-h",
        "--help",
    }:
        arguments.insert(0, "chat")
    args = build_parser().parse_args(arguments)
    if args.command == "configure":
        return _configure_command(args)
    if args.command == "trace":
        try:
            store = SessionStore(Workspace(Path.cwd()))
            identifier = args.session_id or store.latest()
            print(json.dumps(store.read_events(identifier, limit=args.limit), indent=2))
            return 0
        except (OSError, ValueError, SessionError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if args.command == "sessions":
        try:
            for row in SessionStore(Workspace(Path.cwd())).list_sessions():
                when = datetime.fromtimestamp(row["updated"]).strftime("%Y-%m-%d %H:%M")
                print(f"{row['id']}  {when}  {row['model']}")
            return 0
        except (OSError, ValueError, OverflowError, SessionError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
    output_format = getattr(args, "output_format", "text")
    auto = getattr(args, "auto", False)
    read_only = getattr(args, "read_only", False) or (
        output_format != "text" and not auto
    )
    report = TaskReport(output_format, read_only, getattr(args, "check", []))
    try:
        code = await _dispatch(args, report)
    except asyncio.CancelledError:
        print("Cancelled.", file=sys.stderr)
        code = 130
    except (
        ModelConfigError,
        ModelProviderError,
        ModelBudgetExceeded,
        SessionError,
        CheckpointError,
        ContextLimitError,
        OSError,
        ValueError,
    ) as exc:
        report.error_type = type(exc).__name__
        print(str(exc), file=sys.stderr)
        code = 2 if isinstance(exc, ModelConfigError) else 1
    report.finish(code)
    return code


async def _dispatch(args: argparse.Namespace, report: TaskReport) -> int:
    if report.read_only and (getattr(args, "auto", False) or report.checks):
        print(
            "Read-only mode disallows --auto and --check. "
            "Batch runs are read-only by default.",
            file=sys.stderr,
        )
        return 2
    if any(not command.strip() for command in report.checks):
        print("A non-empty --check command is required.", file=sys.stderr)
        return 2
    if any(
        value is not None and value < 1
        for value in (args.max_model_calls, args.max_output_tokens)
    ):
        print("Model call and output token limits must be positive.", file=sys.stderr)
        return 2
    if args.command == "evaluate":
        return await _evaluate_command(args)
    config = None
    if not getattr(args, "resume", None):
        config = _resolve_with_profile(args.provider, args.model, args.base_url)
    if args.command == "review":
        assert config is not None
        return await _review_command(args, config, report)
    if args.max_steps < 1 or (
        args.context_budget_chars is not None and args.context_budget_chars < 8000
    ):
        print(
            "Step limit must be positive and context budget must be at least 8000.",
            file=sys.stderr,
        )
        return 2
    return await _run_command(args, config, report)


def _resolve_with_profile(
    provider: str | None, model: str | None, base_url: str | None
) -> ModelConfig:
    return resolve_model_config(provider, model, base_url, defaults=load_profile())


def _configure_command(args: argparse.Namespace) -> int:
    try:
        if args.from_env:
            config = resolve_model_config(args.provider, args.model, args.base_url)
        else:
            if not sys.stdin.isatty():
                raise ModelConfigError(
                    "Use an interactive terminal, or configure --from-env to import environment values."
                )
            try:
                saved = load_profile()
            except ModelConfigError:
                saved = None
            selected = (
                (
                    args.provider
                    or os.environ.get("CODING_AGENT_PROVIDER")
                    or (saved.provider if saved else "deepseek")
                )
                .strip()
                .casefold()
            )
            if selected not in PROVIDER_KEY_VARIABLES:
                raise ModelConfigError(
                    "Choose a supported model provider with --provider."
                )
            environment = dict(os.environ)
            key = getpass(
                "API key (hidden; leave blank to keep current value): "
            ).strip()
            if key:
                environment[PROVIDER_KEY_VARIABLES[selected]] = key
            config = resolve_model_config(
                args.provider,
                args.model,
                args.base_url,
                defaults=saved,
                environ=environment,
            )
        save_profile(config)
        print(
            f"Saved personal configuration: {config_path()}\nModel: {config.provider}/{config.model}\nRun coding-agent in a project folder to start."
        )
        return 0
    except (ModelConfigError, EOFError) as exc:
        print(str(exc) or "Configuration input ended.", file=sys.stderr)
        return 2


def _model_client(
    config: ModelConfig, *, max_output_tokens: int | None = None
) -> ChatModel:
    options: _ClientOptions = {}
    if max_output_tokens is not None:
        options["max_output_tokens"] = max_output_tokens
    if config.provider == "deepseek":
        return DeepSeekClient(api_key=config.api_key, model=config.model, **options)
    return OpenAICompatibleClient(
        api_key=config.api_key, model=config.model, base_url=config.base_url, **options
    )


async def _evaluate_command(args: argparse.Namespace) -> int:
    if (
        args.max_steps < 1
        or not math.isfinite(args.timeout_seconds)
        or args.timeout_seconds <= 0
    ):
        print("Step limit and timeout must be positive and finite.", file=sys.stderr)
        return 2
    try:
        config = None
        model = None
        # A provider must be selected explicitly so the default demo works without credentials.
        if args.provider is not None:
            config = _resolve_with_profile(args.provider, args.model, args.base_url)
            model = _model_client(
                config, max_output_tokens=args.max_output_tokens or 1024
            )
        elif args.model or args.base_url or args.max_output_tokens:
            raise ModelConfigError("Select --provider to evaluate a real model.")
        report = await evaluate(
            model_factory=(lambda: model) if model is not None else None,
            case_ids=args.cases,
            max_steps=args.max_steps,
            max_model_calls=args.max_model_calls,
            timeout_seconds=args.timeout_seconds,
        )
        if config is not None:
            report["connection"] = {
                "provider": config.provider,
                "model": config.model,
                "base_url": config.base_url,
            }
        if args.report is not None:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(args.report.resolve(), json.dumps(report, indent=2).encode())
        print(f"Evaluation mode: {report['mode']}")
        for case in report["cases"]:
            print(f"{case['id']}: {case['reason']} ({case['duration_seconds']:.2f}s)")
        summary = report["summary"]
        print(f"Passed: {summary['passed']}/{summary['total']}")
        return 0 if summary["passed"] == summary["total"] else 1
    except ModelConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (OSError, ValueError, SessionError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


def _show_metrics(io: TerminalIO, metrics: RunMetrics) -> None:
    io.finish_output()
    io.console.print(
        f"Model calls: {metrics.model_calls} (failed={metrics.failed_model_calls}); "
        f"tools: {metrics.tool_calls} (errors={metrics.tool_errors}); "
        f"compactions: {metrics.compactions}\n"
        f"Reported tokens: input={metrics.input_tokens}, output={metrics.output_tokens}, "
        f"cached={metrics.cached_input_tokens} "
        f"(usage reported for {metrics.usage_reported_calls}/{metrics.model_calls} calls); "
        f"model time={metrics.model_seconds:.2f}s, tool time={metrics.tool_seconds:.2f}s",
        markup=False,
    )


def _resumed_model_config(args: argparse.Namespace, saved: dict) -> ModelConfig:
    provider = args.provider or saved["provider"]
    if provider != saved["provider"]:
        return _resolve_with_profile(provider, args.model, args.base_url)
    model = args.model if args.model is not None else saved["model"]
    base_url = args.base_url
    if base_url is None and provider in {"openai-compatible", "ollama"}:
        base_url = saved["base_url"]
    return _resolve_with_profile(provider, model, base_url)


def _normalize_provider_history(state: AgentState) -> None:
    fields = {
        "audio",
        "content",
        "function_call",
        "name",
        "refusal",
        "role",
        "tool_calls",
    }
    for index, message in enumerate(state.messages):
        if message["role"] != "assistant":
            continue
        portable = {key: value for key, value in message.items() if key in fields}
        if "tool_calls" in portable:
            portable["tool_calls"] = [
                {
                    key: value
                    for key, value in call.items()
                    if key in {"function", "id", "type"}
                }
                for call in portable["tool_calls"]
            ]
        state.messages[index] = portable


def collect_review_scope(
    workspace: Workspace, *, staged: bool, base: str | None
) -> str:
    if not _inside_git_worktree(workspace):
        if staged or base is not None:
            raise RuntimeError("--staged and --base require a Git worktree.")
        return (
            "No Git repository was found. Review the whole workspace using the "
            "available read and search tools; no diff is available."
        )

    # Permission checks and the second diff both use paths relative to workspace.root.
    diff_options = ("diff", "--relative", "--no-ext-diff", "--no-color")
    if base is not None:
        merge_base = _git_text(workspace, "merge-base", "--", base, "HEAD").strip()
        if not merge_base:
            raise RuntimeError(f"Git could not find a merge base for {base!r}.")
        diff_arguments = (*diff_options, f"{merge_base}..HEAD")
        label = (
            f"Committed changes from merge-base {merge_base} to HEAD. "
            "Working-tree changes are excluded. Workspace tools are disabled so "
            "follow-up evidence cannot come from a different version."
        )
    elif staged:
        diff_arguments = (*diff_options, "--cached", "HEAD")
        label = (
            "Staged changes from HEAD to the index. Workspace tools are disabled so "
            "follow-up evidence cannot come from the dirty worktree."
        )
    else:
        diff_arguments = (*diff_options, "HEAD")
        label = (
            "Staged and unstaged tracked changes relative to HEAD, plus unignored "
            "untracked UTF-8 text files."
        )

    tracked, sensitive_tracked = _git_paths(workspace, *diff_arguments)
    protected = set(sensitive_tracked)
    policy = PermissionPolicy(rules=load_settings(workspace).permissions)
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
    sensitive = sorted(protected)
    all_paths = list(tracked)
    if base is None and not staged:
        untracked_names = _untracked_names(workspace)
        safe_untracked, sensitive_untracked = _partition_sensitive(untracked_names)
        restricted = [
            path
            for path in safe_untracked
            if policy.check(
                "read_file",
                ReadFileInput(path=path),
                workspace=workspace,
            )
            != "allow"
        ]
        safe_untracked = [path for path in safe_untracked if path not in restricted]
        sensitive_untracked.extend(restricted)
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
                    "--literal-pathspecs",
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
    return _git_bytes(workspace, *arguments, max_output_bytes=max_output_bytes).decode(
        "utf-8", "replace"
    )


def _git_paths(
    workspace: Workspace, *diff_arguments: str
) -> tuple[list[str], list[str]]:
    raw = _git_bytes(workspace, *diff_arguments, "--name-status", "-z", "--", ".")
    tokens = raw.split(b"\0")
    paths: list[str] = []
    sensitive: list[str] = []
    policy = PermissionPolicy(rules=load_settings(workspace).permissions)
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
        if any(
            is_sensitive_path(Path(path))
            or policy.check(
                "read_file",
                ReadFileInput(path=path),
                workspace=workspace,
            )
            != "allow"
            for path in group
        ):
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


def _task_io(policy: PermissionPolicy, report: TaskReport) -> TerminalIO:
    if report.batch:
        return TerminalIO(policy, console=Console(quiet=True), input_fn=lambda _: "n")
    return TerminalIO(policy)


async def _run_command(
    args: argparse.Namespace, config: ModelConfig | None, report: TaskReport
) -> int:
    task = args.prompt
    if args.command == "run":
        if task == "-":
            if sys.stdin.isatty():
                print("Pipe the task to stdin when using -.", file=sys.stderr)
                return 2
            data = sys.stdin.buffer.read(1_000_001)
            if len(data) > 1_000_000:
                print("Task exceeds the stdin limit of 1 MB.", file=sys.stderr)
                return 2
            try:
                task = data.decode("utf-8-sig").strip()
            except UnicodeDecodeError:
                print("Task input must be UTF-8.", file=sys.stderr)
                return 2
        elif task is None and not report.batch:
            try:
                task = input("Task: ").strip()
            except EOFError:
                task = ""
        if not task or not task.strip():
            print("A non-empty coding task is required.", file=sys.stderr)
            return 2

    io = None
    extensions = None
    try:
        workspace = Workspace(Path.cwd())
        settings = load_settings(workspace)
        if args.context_budget_chars is not None:
            settings.context_budget_chars = args.context_budget_chars
        policy = (
            PermissionPolicy(auto=args.auto, rules=settings.permissions)
            if settings.permissions
            else PermissionPolicy(auto=args.auto)
        )
        context = ProjectContext(workspace, policy)
        store = SessionStore(workspace)
        resume = getattr(args, "resume", None)
        identifier = store.latest() if resume == "latest" else resume
        if identifier is None:
            assert config is not None
            identifier = store.create(
                config.model, provider=config.provider, base_url=config.base_url
            )
        report.session_id = identifier
        with ExitStack() as stack:
            stack.enter_context(store.lock(identifier))
            state, _ = store.load(identifier)
            if resume:
                saved = store.model_config(identifier)
                config = _resumed_model_config(args, saved)
                connection_changed = (
                    config.provider != saved["provider"]
                    or config.model != saved["model"]
                    or (
                        saved["base_url"] is not None
                        and config.base_url.rstrip("/") != saved["base_url"].rstrip("/")
                    )
                )
                if connection_changed:
                    # Opaque reasoning and tool signatures belong to the previous connection.
                    _normalize_provider_history(state)
            assert config is not None
            system_prompt = _project_prompt(context)
            if report.read_only:
                system_prompt += (
                    "\nRead-only run. Inspect and explain or propose changes. "
                    "Editing, shell commands, hooks and MCP are disabled."
                )
            elif report.checks:
                system_prompt += (
                    "\nThe CLI will run the user's required checks after your final reply. "
                    "Do not claim these checks have already passed."
                )
            if resume:
                repair_interrupted_tools(state)
                state.messages = [
                    {"role": "system", "content": system_prompt},
                    *[
                        message
                        for message in state.messages
                        if message["role"] != "system"
                    ],
                ]
                state.verification_command = None
                state.workspace_dirty |= bool(state.changed_files)
                state.messages.append(
                    {
                        "role": "user",
                        "content": "Session resumed. Inspect current files before relying on earlier evidence.\n"
                        + workspace.summary(),
                    }
                )
            else:
                state.messages = list(
                    initial_messages(system_prompt, workspace.summary())
                )
            io = _task_io(policy, report)
            io.console.print(
                f"Workspace: {workspace.root}", markup=False, soft_wrap=True
            )
            io.console.print(
                f"Model: {config.provider}/{config.model}", markup=False, soft_wrap=True
            )
            io.console.print(f"Session: {identifier}", markup=False)
            if args.auto and report.batch:
                print(
                    "Warning: --auto enables edits and shell commands.", file=sys.stderr
                )
            elif args.auto:
                io.console.print(
                    "Warning: --auto allows model-requested writes and shell commands "
                    "with your current user permissions.",
                    style="bold yellow",
                    markup=False,
                )
            model = _model_client(config, max_output_tokens=args.max_output_tokens)
            checkpoints = CheckpointManager(store, identifier, workspace)
            recovered = checkpoints.recover()
            if recovered:
                state.workspace_dirty = True
                state.changed_files.update(recovered)
                state.messages.append(
                    {
                        "role": "user",
                        "content": "Recovered interrupted file operations. Inspect and verify: "
                        + ", ".join(recovered),
                    }
                )
            local_tools = LocalTools(
                workspace,
                policy,
                io,
                allow_edit=not report.read_only,
                allow_command=not report.read_only,
                project_context=context,
                checkpoints=checkpoints,
            )
            extensions = ExtensionTools(local_tools, settings, context, model)

            def save(current: AgentState) -> None:
                nonlocal state
                state = current
                report.state = current
                store.save(
                    identifier,
                    current,
                    config.model,
                    provider=config.provider,
                    base_url=config.base_url,
                )

            def starting_server() -> None:
                state.workspace_dirty = True
                save(state)

            def record_event(event: dict) -> None:
                store.append_event(identifier, event)
                report.on_event(event)

            try:
                await extensions.connect(on_launch=starting_server)
                agent = CodingAgent(
                    model,
                    io,
                    extensions.definitions,
                    extensions.execute,
                    max_steps=args.max_steps,
                    max_model_calls=args.max_model_calls,
                    on_state=save,
                    on_event=record_event,
                    context_budget_chars=settings.context_budget_chars,
                    final_check=(lambda: report.run_checks(local_tools, record_event))
                    if report.checks
                    else None,
                )
                extensions.model = agent.model
                agent.workspace_dirty_on_start = state.workspace_dirty
                if args.command == "chat":
                    return await _chat(
                        agent,
                        workspace,
                        io,
                        task,
                        state=state,
                        context=context,
                        checkpoints=checkpoints,
                        settings=settings,
                        save=save,
                    )
                checkpoints.begin_turn(task)
                result = await agent.run(
                    task, system_prompt, workspace_summary=workspace.summary()
                )
                report.result = result
                _show_metrics(io, state.metrics)
                return _exit_code(result, sys.stderr)
            finally:
                await extensions.close()
    finally:
        if io is not None:
            io.finish_output()


def _project_prompt(context: ProjectContext) -> str:
    prompt = development_prompt()
    instructions = context.instructions_for(".")
    if instructions:
        prompt += "\n\n" + instructions
    catalog = context.skill_catalog()
    if catalog:
        prompt += (
            "\n\nAvailable project skills. Use load_skill to read a workflow.\n"
            + catalog
        )
    return prompt


async def _chat(
    agent: CodingAgent,
    workspace: Workspace,
    io: TerminalIO,
    task: str | None,
    *,
    state: AgentState,
    context: ProjectContext,
    checkpoints: CheckpointManager,
    settings: Settings,
    save: Callable[[AgentState], None],
) -> int:
    system_prompt = _project_prompt(context)
    save(state)
    io.console.print("Interactive session. Type /help for commands.", markup=False)
    while True:
        if task is None:
            try:
                task = io.input_fn("You: ")
            except EOFError:
                break

        match task.strip():
            case "/exit":
                break
            case "/help":
                io.console.print(
                    "/help  Show commands\n"
                    "/clear Clear conversation history\n"
                    "/compact Summarize earlier context\n"
                    "/stats Show session usage and timing\n"
                    "/skills List project skills\n"
                    "/skill NAME [arguments] Run a project workflow\n"
                    "/checkpoints List saved file checkpoints\n"
                    "/rewind ID Restore file edits after confirmation\n"
                    "/exit  End the session",
                    markup=False,
                )
            case "/clear":
                system_prompt = _project_prompt(context)
                state = AgentState(
                    list(initial_messages(system_prompt, workspace.summary())),
                    workspace_dirty=state.workspace_dirty,
                    changed_files=state.changed_files.copy(),
                    metrics=state.metrics,
                )
                io.console.print("Conversation cleared.", markup=False)
                if state.workspace_dirty:
                    print("The latest changes are unverified.", file=sys.stderr)
                save(state)
            case "/compact":
                try:
                    agent.model.begin_turn(
                        state.metrics, max_model_calls=agent.max_model_calls
                    )
                    await compact_context(
                        state, agent.model, budget_chars=settings.context_budget_chars
                    )
                    state.metrics.compactions += 1
                    agent.model.emit("compaction_completed")
                    io.console.print("Earlier context summarized.", markup=False)
                except (
                    ModelProviderError,
                    ModelBudgetExceeded,
                    ContextLimitError,
                ) as exc:
                    print(str(exc), file=sys.stderr)
                finally:
                    save(state)
            case "/stats":
                _show_metrics(io, state.metrics)
            case "/skills":
                io.console.print(
                    context.skill_catalog() or "No project skills found.", markup=False
                )
            case "/checkpoints":
                for checkpoint in checkpoints.list_checkpoints():
                    io.console.print(
                        f"{checkpoint['id']}  {checkpoint['task']}  {', '.join(checkpoint['files'])}",
                        markup=False,
                    )
            case rewind if rewind.startswith("/rewind "):
                try:
                    identifier = rewind.split(maxsplit=1)[1]
                    answer = (
                        io.input_fn("Restore checkpoint file edits? [y/N]: ")
                        .strip()
                        .casefold()
                    )
                    if answer in {"y", "yes"}:
                        state.workspace_dirty = True
                        state.verification_command = None
                        save(state)
                        paths = checkpoints.rewind(identifier)
                        state.changed_files.update(paths)
                        state.messages.append(
                            {
                                "role": "user",
                                "content": f"File checkpoint {identifier} restored. Re-read and verify these files: {', '.join(paths)}",
                            }
                        )
                        save(state)
                        io.console.print(
                            "Restored files. Verification is pending.", markup=False
                        )
                except (CheckpointError, EOFError) as exc:
                    print(str(exc), file=sys.stderr)
            case prompt if prompt:
                try:
                    if prompt.startswith("/skill "):
                        parts = prompt.split(maxsplit=2)
                        skill_id = f"manual-skill-{len(state.messages)}"
                        skill_arguments = json.dumps(
                            {
                                "name": parts[1],
                                "arguments": parts[2] if len(parts) == 3 else "",
                            }
                        )
                        state.messages.extend(
                            [
                                {"role": "user", "content": prompt},
                                {
                                    "role": "assistant",
                                    "content": None,
                                    "tool_calls": [
                                        {
                                            "id": skill_id,
                                            "type": "function",
                                            "function": {
                                                "name": "load_skill",
                                                "arguments": skill_arguments,
                                            },
                                        }
                                    ],
                                },
                            ]
                        )
                        save(state)
                        skill = await agent.execute_tool(
                            ToolCall(skill_id, "load_skill", skill_arguments)
                        )
                        state.messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": skill_id,
                                "content": skill.content,
                            }
                        )
                        if skill.workspace_may_have_changed:
                            state.workspace_dirty = True
                            state.verification_command = None
                        save(state)
                        if skill.is_error:
                            await io.show_tool_result(skill)
                            task = None
                            continue
                        prompt = skill.content
                    elif prompt.startswith("/"):
                        io.console.print("Unknown command. Type /help.", markup=False)
                        task = None
                        continue
                    checkpoints.begin_turn(prompt)
                    result = await agent.run_turn(prompt, state)
                except (
                    ModelProviderError,
                    ModelBudgetExceeded,
                    ContextLimitError,
                    ValueError,
                ) as exc:
                    io.finish_output()
                    print(str(exc), file=sys.stderr)
                else:
                    io.finish_output()
                    _exit_code(result, sys.stderr)
                finally:
                    repair_interrupted_tools(state)
                    save(state)
                    _show_metrics(io, state.metrics)
                    io.policy.reset_edit_approval()

        task = None

    if state.workspace_dirty:
        print("The latest changes are unverified.", file=sys.stderr)
        return 1
    return 0


async def _review_command(
    args: argparse.Namespace, config: ModelConfig, report: TaskReport
) -> int:
    workspace = Workspace(Path.cwd())
    try:
        settings = load_settings(workspace)
        diff_scope = await asyncio.to_thread(
            collect_review_scope,
            workspace,
            staged=args.staged,
            base=args.base,
        )
    except RuntimeError as exc:
        report.error_type = "ReviewScopeError"
        print(str(exc), file=sys.stderr)
        return 1

    policy = PermissionPolicy(rules=settings.permissions)
    io = _task_io(policy, report)
    model = _model_client(config, max_output_tokens=args.max_output_tokens)
    context = ProjectContext(workspace, policy)
    local_tools = LocalTools(
        workspace,
        policy,
        io,
        allow_edit=False,
        allow_command=not report.read_only,
        project_context=context,
    )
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
    elif report.read_only:
        diff_scope += "\n\nShell commands are disabled for this review."

    def record(current: AgentState) -> None:
        report.state = current

    agent = CodingAgent(
        model,
        io,
        []
        if scoped
        else tool_definitions(include_edit=False, include_command=not report.read_only),
        execute_review_tool,
        max_steps=30,
        max_model_calls=args.max_model_calls,
        on_state=record,
        on_event=report.on_event,
    )
    agent.context_budget_chars = settings.context_budget_chars
    try:
        prompt = review_prompt(diff_scope)
        if not scoped:
            prompt += "\n\n" + context.instructions_for(".")
        result = await agent.run(
            "Review the selected changes and report only actionable findings.",
            prompt,
            workspace_summary=(
                f"Workspace: {workspace.root}\nReview uses an immutable Git scope."
                if scoped
                else workspace.summary()
            ),
        )
        report.result = result
    finally:
        io.finish_output()
        _show_metrics(io, report.state.metrics)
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
