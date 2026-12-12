import builtins
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from fakes import FakeModel, assistant_turn

from coding_agent import cli
from coding_agent.agent import ToolCall
from coding_agent.providers import ModelConfig
from coding_agent.sessions import SessionStore
from coding_agent.user_config import save_profile
from coding_agent.workspace import Workspace


def configure(monkeypatch):
    for variable in (
        "DEEPSEEK_API_KEY",
        "CODING_AGENT_PROVIDER",
        "CODING_AGENT_MODEL",
        "CODING_AGENT_BASE_URL",
    ):
        monkeypatch.delenv(variable, raising=False)
    save_profile(
        ModelConfig(
            "deepseek",
            "personal-model",
            "https://api.deepseek.com",
            "personal-private-key",
        )
    )


@pytest.mark.asyncio
async def test_bare_command_opens_interactive_session_in_current_project(
    monkeypatch, tmp_path, capsys
):
    configure(monkeypatch)
    project = tmp_path / "another-project"
    project.mkdir()
    monkeypatch.chdir(project)
    model = FakeModel([])
    monkeypatch.setattr(cli, "_model_client", lambda *a, **k: model)
    monkeypatch.setattr(builtins, "input", lambda _: "/exit")

    assert await cli.async_main([]) == 0
    output = capsys.readouterr().out
    assert f"Workspace: {project}" in output
    assert "deepseek/personal-model" in output
    assert "Interactive session" in output
    assert "personal-private-key" not in output
    store = SessionStore(Workspace(project))
    assert store.latest()
    assert not model.messages


@pytest.mark.asyncio
async def test_initial_task_and_resume_shortcuts_keep_current_project_context(
    monkeypatch, tmp_path
):
    configure(monkeypatch)
    project = tmp_path / "target"
    project.mkdir()
    (project / "project.py").write_text("project_marker = 42\n", encoding="utf-8")
    (project / "AGENTS.md").write_text(
        "Instructions for this target only.", encoding="utf-8"
    )
    monkeypatch.chdir(project)
    monkeypatch.setattr(builtins, "input", lambda _: "/exit")
    model = FakeModel(
        [
            assistant_turn(
                tool_calls=(
                    ToolCall("read", "read_file", json.dumps({"path": "project.py"})),
                )
            ),
            assistant_turn("Inspected project_marker."),
        ]
    )
    monkeypatch.setattr(cli, "_model_client", lambda *a, **k: model)

    assert await cli.async_main(["Inspect this project", "--max-model-calls", "2"]) == 0
    assert "Instructions for this target only." in model.messages[0][0]["content"]
    assert "project_marker = 42" in str(model.messages[-1])
    assert any(
        str(project) in message.get("content", "") for message in model.messages[0]
    )
    assert await cli.async_main(["--resume"]) == 0
    store = SessionStore(Workspace(project))
    assert len(store.list_sessions()) == 1


def test_console_script_opens_from_another_directory_without_loading_project_env(
    monkeypatch, tmp_path
):
    configure(monkeypatch)
    project = tmp_path / "external-project"
    project.mkdir()
    (project / ".env").write_text(
        "CODING_AGENT_PROVIDER=do-not-load-me\n", encoding="utf-8"
    )
    executable = Path(sys.executable).with_name(
        "coding-agent.exe" if os.name == "nt" else "coding-agent"
    )

    result = subprocess.run(
        [str(executable)],
        cwd=project,
        input="/exit\n",
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )

    assert result.returncode == 0, result.stderr
    assert f"Workspace: {project}" in result.stdout
    assert "personal-model" in result.stdout
    assert "personal-private-key" not in result.stdout + result.stderr
    assert not (project / ".venv").exists()
