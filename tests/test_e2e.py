import asyncio
import hashlib
import json
import os
import subprocess
import sys

import pytest
from fakes import FakeIO, FakeModel, assistant_turn

from coding_agent.agent import CodingAgent, ToolCall
from coding_agent.cli import collect_review_scope
from coding_agent.deepseek import DeepSeekClient
from coding_agent.permissions import PermissionPolicy
from coding_agent.prompts import development_prompt, review_prompt
from coding_agent.tools import LocalTools, tool_definitions
from coding_agent.workspace import Workspace

pytestmark = pytest.mark.asyncio


def _call(identifier: str, name: str, **arguments) -> ToolCall:
    return ToolCall(identifier, name, json.dumps(arguments))


def _pytest_command() -> str:
    return subprocess.list2cmdline([sys.executable, "-m", "pytest", "-q"])


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _git(repo, *arguments):
    return subprocess.run(
        ["git", *arguments],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    ).stdout


def _agent(workspace: Workspace, model: FakeModel, *, allow_edit: bool = True):
    io = FakeIO()
    tools = LocalTools(
        workspace, PermissionPolicy(auto=True), io, allow_edit=allow_edit
    )
    agent = CodingAgent(
        model,
        io,
        tool_definitions(include_edit=allow_edit),
        tools.execute,
    )
    return agent, io


async def test_empty_workspace_builds_project_and_verifies(tmp_path):
    module = "def add(left: int, right: int) -> int:\n    return left + right\n"
    test = "from calculator import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n"
    verify = _pytest_command()
    model = FakeModel(
        [
            assistant_turn(
                tool_calls=(
                    _call(
                        "edit-module",
                        "edit_file",
                        path="calculator.py",
                        old_text="",
                        new_text=module,
                    ),
                )
            ),
            assistant_turn(
                tool_calls=(
                    _call(
                        "edit-test",
                        "edit_file",
                        path="test_calculator.py",
                        old_text="",
                        new_text=test,
                    ),
                )
            ),
            assistant_turn(
                tool_calls=(
                    _call(
                        "verify",
                        "run_command",
                        command=verify,
                        cwd=".",
                        timeout_seconds=30,
                        purpose="verify",
                    ),
                )
            ),
            assistant_turn("Project created and tests pass."),
        ]
    )
    workspace = Workspace(tmp_path)
    agent, _ = _agent(workspace, model)

    result = await agent.run(
        "Create a tiny tested Python project.",
        development_prompt(),
        workspace_summary=workspace.summary(),
    )

    assert result.status == "verified"
    assert result.changed_files == ("calculator.py", "test_calculator.py")
    assert result.verification_command == verify
    assert (tmp_path / "calculator.py").read_text(encoding="utf-8") == module


async def test_existing_bug_is_explored_fails_once_then_is_fixed(tmp_path):
    original = "def add(left: int, right: int) -> int:\n    return left - right\n"
    wrong = (
        "def add(left: int, right: int) -> int:\n"
        "    return left * right  # deliberately wrong\n"
    )
    fixed = "def add(left: int, right: int) -> int:\n    return left + right\n"
    (tmp_path / "calculator.py").write_text(
        original, encoding="utf-8", newline=""
    )
    (tmp_path / "test_calculator.py").write_text(
        "from calculator import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n",
        encoding="utf-8",
        newline="",
    )
    verify = _pytest_command()
    model = FakeModel(
        [
            assistant_turn(
                tool_calls=(
                    _call("search", "search_text", pattern="return", path="."),
                )
            ),
            assistant_turn(
                tool_calls=(_call("read", "read_file", path="calculator.py"),)
            ),
            assistant_turn(
                tool_calls=(
                    _call(
                        "wrong-edit",
                        "edit_file",
                        path="calculator.py",
                        old_text="return left - right",
                        new_text="return left * right  # deliberately wrong",
                        expected_sha256=_sha(original),
                    ),
                )
            ),
            assistant_turn(
                tool_calls=(
                    _call(
                        "failed-verify",
                        "run_command",
                        command=verify,
                        cwd=".",
                        timeout_seconds=30,
                        purpose="verify",
                    ),
                )
            ),
            assistant_turn(
                tool_calls=(
                    _call(
                        "correct-edit",
                        "edit_file",
                        path="calculator.py",
                        old_text="return left * right  # deliberately wrong",
                        new_text="return left + right",
                        expected_sha256=_sha(wrong),
                    ),
                )
            ),
            assistant_turn(
                tool_calls=(
                    _call(
                        "passed-verify",
                        "run_command",
                        command=verify,
                        cwd=".",
                        timeout_seconds=30,
                        purpose="verify",
                    ),
                )
            ),
            assistant_turn("The defect is fixed and the test passes."),
        ]
    )
    workspace = Workspace(tmp_path)
    agent, io = _agent(workspace, model)

    result = await agent.run("Fix the failing addition.", development_prompt())

    command_results = [
        item
        for call, item in zip(io.tool_calls, io.tool_results)
        if call.name == "run_command"
    ]
    assert command_results[0].is_error
    assert not command_results[1].is_error
    assert result.status == "verified"
    assert (tmp_path / "calculator.py").read_text(encoding="utf-8") == fixed


async def test_review_reports_seeded_defect_without_changing_tracked_files(tmp_path):
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.name", "Test User")
    _git(tmp_path, "config", "user.email", "test@example.com")
    safe = (
        "def divide(left: int, right: int) -> float:\n"
        "    if right == 0:\n"
        "        raise ValueError('right must be non-zero')\n"
        "    return left / right\n"
    )
    defect = "def divide(left: int, right: int) -> float:\n    return left / right\n"
    target = tmp_path / "calculator.py"
    target.write_text(safe, encoding="utf-8")
    _git(tmp_path, "add", "calculator.py")
    _git(tmp_path, "commit", "-qm", "safe division")
    target.write_text(defect, encoding="utf-8")
    before_hash = hashlib.sha256(target.read_bytes()).hexdigest()
    before_diff = _git(tmp_path, "diff", "--", "calculator.py")
    finding = (
        "Severity: high; File: calculator.py; Line: 2; "
        "Impact: division by zero now leaks ZeroDivisionError; "
        "Suggested fix: restore the explicit zero check."
    )
    model = FakeModel(
        [
            assistant_turn(
                tool_calls=(_call("read", "read_file", path="calculator.py"),)
            ),
            assistant_turn(finding),
        ]
    )
    workspace = Workspace(tmp_path)
    agent, _ = _agent(workspace, model, allow_edit=False)
    scope = collect_review_scope(workspace, staged=False, base=None)

    result = await agent.run("Review the selected change.", review_prompt(scope))

    assert result.text == finding
    assert "calculator.py" in result.text and "Line: 2" in result.text
    assert hashlib.sha256(target.read_bytes()).hexdigest() == before_hash
    assert _git(tmp_path, "diff", "--", "calculator.py") == before_diff


@pytest.mark.live
@pytest.mark.skipif(
    os.environ.get("RUN_LIVE_DEEPSEEK") != "1"
    or not os.environ.get("DEEPSEEK_API_KEY"),
    reason="set RUN_LIVE_DEEPSEEK=1 and DEEPSEEK_API_KEY to opt in",
)
async def test_live_deepseek_builds_and_verifies_one_function_project(tmp_path):
    workspace = Workspace(tmp_path)
    io = FakeIO()
    tools = LocalTools(workspace, PermissionPolicy(auto=True), io)
    model = DeepSeekClient(os.environ["DEEPSEEK_API_KEY"])
    agent = CodingAgent(model, io, tool_definitions(), tools.execute, max_steps=20)

    result = await agent.run(
        "Create answer.py with answer() returning 42, create test_answer.py, and run pytest.",
        development_prompt(),
        workspace_summary=workspace.summary(),
    )

    assert result.status == "verified"
    assert result.verification_command is not None
    assert {"answer.py", "test_answer.py"}.issubset(result.changed_files)
    assert "def answer" in (tmp_path / "answer.py").read_text(encoding="utf-8")
    completed = await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "-m", "pytest", "-q"],
        cwd=tmp_path,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    assert completed.returncode == 0, completed.stdout
