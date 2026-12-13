import builtins
import io
import subprocess
from dataclasses import dataclass

import pytest
from rich.console import Console

from coding_agent import cli
from coding_agent.agent import AgentResult
from coding_agent.cli import TerminalIO, async_main, build_parser
from coding_agent.permissions import ApprovalRequest, PermissionPolicy
from coding_agent.tools import EditFileInput
from coding_agent.workspace import Workspace


def test_run_accepts_prompt_and_options():
    args = build_parser().parse_args(
        [
            "run",
            "Add a test",
            "--auto",
            "--model",
            "deepseek-v4-flash",
            "--max-steps",
            "5",
        ]
    )

    assert args.command == "run"
    assert args.prompt == "Add a test"
    assert args.auto is True
    assert args.model == "deepseek-v4-flash"
    assert args.max_steps == 5


def test_run_accepts_no_prompt():
    args = build_parser().parse_args(["run"])

    assert args.prompt is None


@pytest.mark.parametrize(
    ("options", "staged", "base"),
    [
        ([], False, None),
        (["--staged"], True, None),
        (["--base", "main"], False, "main"),
    ],
)
def test_review_accepts_diff_scope(options, staged, base):
    args = build_parser().parse_args(["review", *options])

    assert args.command == "review"
    assert args.staged is staged
    assert args.base == base


def test_review_rejects_conflicting_diff_scopes():
    with pytest.raises(SystemExit) as exit_info:
        build_parser().parse_args(["review", "--staged", "--base", "main"])

    assert exit_info.value.code == 2


@pytest.mark.asyncio
async def test_review_without_api_key_fails_concisely(monkeypatch, capsys):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)

    assert await async_main(["review"]) != 0

    error = capsys.readouterr().err
    assert "DEEPSEEK_API_KEY" in error
    assert "Traceback" not in error


@dataclass
class _Assembly:
    api_key: str | None = None
    model: str | None = None
    workspace: Workspace | None = None
    auto: bool | None = None
    max_steps: int | None = None
    task: str | None = None
    system_prompt: str | None = None
    workspace_summary: str | None = None


def _install_run_fakes(monkeypatch, assembly: _Assembly):
    class FakeDeepSeekClient:
        def __init__(self, api_key, model="deepseek-flash"):
            assembly.api_key = api_key
            assembly.model = model

    class FakePolicy:
        def __init__(self, auto=False):
            assembly.auto = auto

        def remember_all_edits(self):
            return None

    class FakeTools:
        def __init__(self, workspace, policy, io, **_kwargs):
            assembly.workspace = workspace
            self.workspace = workspace
            self.policy = policy
            self.io = io
            self.allow_edit = _kwargs.get("allow_edit", True)
            self.allow_command = _kwargs.get("allow_command", True)

        async def execute(self, _call):
            raise AssertionError("No tool call expected")

    class FakeAgent:
        def __init__(
            self, model, io, tool_definitions, execute_tool, max_steps=30, **_kwargs
        ):
            assembly.max_steps = max_steps
            self.model = model

        async def run(
            self, task, system_prompt, *, workspace_summary=None
        ) -> AgentResult:
            assembly.task = task
            assembly.system_prompt = system_prompt
            assembly.workspace_summary = workspace_summary
            return AgentResult("done", "verified", (), None)

    monkeypatch.setattr(cli, "DeepSeekClient", FakeDeepSeekClient)
    monkeypatch.setattr(cli, "PermissionPolicy", FakePolicy)
    monkeypatch.setattr(cli, "LocalTools", FakeTools)
    monkeypatch.setattr(cli, "CodingAgent", FakeAgent)


@pytest.mark.asyncio
async def test_run_assembles_workspace_model_permissions_and_limits(
    monkeypatch, tmp_path
):
    assembly = _Assembly()
    _install_run_fakes(monkeypatch, assembly)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "secret-key")

    result = await async_main(
        [
            "run",
            "Add a test",
            "--auto",
            "--model",
            "deepseek-v4-pro",
            "--max-steps",
            "7",
        ]
    )

    assert result == 0
    assert assembly.api_key == "secret-key"
    assert assembly.model == "deepseek-v4-pro"
    assert assembly.auto is True
    assert assembly.max_steps == 7
    assert assembly.task == "Add a test"
    assert assembly.workspace is not None
    assert assembly.workspace_summary is not None
    assert assembly.system_prompt is not None
    assert assembly.workspace.root == tmp_path.resolve()
    assert str(tmp_path.resolve()) in assembly.workspace_summary
    assert "inspect" in assembly.system_prompt.lower()
    assert "verification" in assembly.system_prompt.lower()


@pytest.mark.asyncio
async def test_run_defaults_to_deepseek_flash_and_thirty_steps(monkeypatch, tmp_path):
    assembly = _Assembly()
    _install_run_fakes(monkeypatch, assembly)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "secret-key")

    assert await async_main(["run", "Check the project"]) == 0

    assert assembly.model == "deepseek-flash"
    assert assembly.max_steps == 30
    assert assembly.auto is False


@pytest.mark.asyncio
async def test_run_without_api_key_fails_concisely(monkeypatch, capsys):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)

    assert await async_main(["run", "hello"]) != 0

    error = capsys.readouterr().err
    assert "DEEPSEEK_API_KEY" in error
    assert "Traceback" not in error


@pytest.mark.asyncio
async def test_run_without_prompt_reads_one_task_and_exits(monkeypatch, tmp_path):
    assembly = _Assembly()
    _install_run_fakes(monkeypatch, assembly)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "secret-key")
    calls = 0

    def fake_input(_prompt=""):
        nonlocal calls
        calls += 1
        return "Build the project"

    monkeypatch.setattr(builtins, "input", fake_input)

    assert await async_main(["run"]) == 0
    assert calls == 1
    assert assembly.task == "Build the project"


@pytest.mark.asyncio
async def test_terminal_io_can_remember_all_edits(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    target = tmp_path / "app.py"
    target.write_text("value = 1\n", encoding="utf-8")
    policy = PermissionPolicy()
    terminal = TerminalIO(
        policy,
        console=Console(file=io.StringIO(), force_terminal=False),
        input_fn=lambda _prompt: "a",
    )

    approved = await terminal.approve(ApprovalRequest("edit_file", "Edit app.py?"))

    assert approved is True
    assert (
        policy.check(
            "edit_file",
            EditFileInput(
                path="app.py",
                old_text="value = 1",
                new_text="value = 2",
                expected_sha256="0" * 64,
            ),
        )
        == "allow"
    )


@pytest.mark.asyncio
async def test_terminal_io_treats_all_choice_as_decline_for_commands():
    policy = PermissionPolicy()
    terminal = TerminalIO(
        policy,
        console=Console(file=io.StringIO(), force_terminal=False),
        input_fn=lambda _prompt: "a",
    )

    approved = await terminal.approve(
        ApprovalRequest("run_command", "Command: echo hi\nWorking directory: C:/work")
    )

    assert approved is False


@pytest.mark.asyncio
async def test_terminal_io_preserves_stream_fragments_without_extra_newlines():
    output = io.StringIO()
    terminal = TerminalIO(
        PermissionPolicy(),
        console=Console(file=output, force_terminal=False, color_system=None),
    )

    await terminal.write_text("Hel")
    await terminal.write_text("lo")
    terminal.finish_output()

    assert output.getvalue() == "Hello\n"


def test_installed_console_script_displays_help():
    result = subprocess.run(
        ["coding-agent", "--help"], capture_output=True, text=True, check=False
    )

    assert result.returncode == 0
    for command in ("run", "chat", "sessions", "trace", "review", "evaluate"):
        assert command in result.stdout


@pytest.mark.parametrize("command", ["run", "chat", "review"])
def test_commands_accept_provider_model_and_base_url(command):
    args = build_parser().parse_args(
        [
            command,
            "--provider",
            "openai-compatible",
            "--model",
            "team/code-model",
            "--base-url",
            "http://localhost:8000/v1",
        ]
    )

    assert args.provider == "openai-compatible"
    assert args.model == "team/code-model"
    assert args.base_url == "http://localhost:8000/v1"


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["run", "chat", "review"])
async def test_commands_use_the_selected_provider(monkeypatch, tmp_path, command):
    from coding_agent.agent import AssistantTurn

    received = []

    class CustomEndpoint:
        def __init__(self, api_key, model, base_url):
            received.append((api_key, model, base_url))

        async def complete(self, messages, tools, on_text=None):
            return AssistantTurn({"role": "assistant", "content": "Done"}, "Done", ())

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "OpenAICompatibleClient", CustomEndpoint)
    monkeypatch.setenv("CODING_AGENT_PROVIDER", "openai")
    monkeypatch.setenv("CODING_AGENT_MODEL", "different-model")
    monkeypatch.setenv("CODING_AGENT_BASE_URL", "https://unused.invalid/v1")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "unrelated-key")
    monkeypatch.setenv("CODING_AGENT_API_KEY", "custom-endpoint-key")
    if command == "chat":
        monkeypatch.setattr(builtins, "input", lambda prompt: "/exit")

    args = [command, "Check this project"] if command in {"run", "chat"} else [command]
    args += [
        "--provider",
        "openai-compatible",
        "--model",
        "team/code-model",
        "--base-url",
        "http://localhost:8000/v1",
    ]

    assert await async_main(args) == 0
    assert received == [
        ("custom-endpoint-key", "team/code-model", "http://localhost:8000/v1")
    ]


@pytest.mark.asyncio
async def test_missing_credentials_names_the_selected_provider_key(monkeypatch, capsys):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "never-share-this-key")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    assert (
        await async_main(["run", "hello", "--provider", "openai", "--model", "any"])
        == 2
    )

    error = capsys.readouterr().err
    assert "OPENAI_API_KEY" in error
    assert "never-share-this-key" not in error


@pytest.mark.asyncio
async def test_builtin_cloud_provider_rejects_base_url_override(monkeypatch, capsys):
    monkeypatch.setenv("OPENAI_API_KEY", "never-share-this-key")

    assert (
        await async_main(
            [
                "review",
                "--provider",
                "openai",
                "--model",
                "any",
                "--base-url",
                "https://unknown.invalid/v1",
            ]
        )
        == 2
    )

    error = capsys.readouterr().err
    assert "openai-compatible" in error
    assert "never-share-this-key" not in error
