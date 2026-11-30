import hashlib
import json
import subprocess

import pytest
from fakes import FakeIO, FakeModel, assistant_turn

from coding_agent import cli
from coding_agent.agent import AgentResult, CodingAgent, ToolCall
from coding_agent.cli import collect_review_scope
from coding_agent.permissions import PermissionPolicy
from coding_agent.prompts import review_prompt
from coding_agent.tools import LocalTools, tool_definitions
from coding_agent.workspace import Workspace


def _git(repo, *arguments):
    result = subprocess.run(
        ["git", *arguments],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return result.stdout.strip()


def _repository(tmp_path):
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.name", "Test User")
    _git(tmp_path, "config", "user.email", "test@example.com")
    (tmp_path / ".gitignore").write_text(".pytest_cache/\n", encoding="utf-8")
    (tmp_path / "staged.py").write_text("value = 'base staged'\n", encoding="utf-8")
    (tmp_path / "unstaged.py").write_text(
        "value = 'base unstaged'\n", encoding="utf-8"
    )
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "initial")
    return Workspace(tmp_path)


def test_default_review_collects_staged_unstaged_and_untracked_text(tmp_path):
    workspace = _repository(tmp_path)
    (tmp_path / "staged.py").write_text(
        "value = 'staged marker'\n", encoding="utf-8"
    )
    _git(tmp_path, "add", "staged.py")
    (tmp_path / "unstaged.py").write_text(
        "value = 'unstaged marker'\n", encoding="utf-8"
    )
    (tmp_path / "new.py").write_text("value = 'untracked marker'\n", encoding="utf-8")
    cache = tmp_path / ".pytest_cache"
    cache.mkdir()
    (cache / "state").write_text("ignored marker", encoding="utf-8")
    (tmp_path / "binary.bin").write_bytes(b"binary marker\x00data")

    scope = collect_review_scope(workspace, staged=False, base=None)

    assert "staged marker" in scope
    assert "unstaged marker" in scope
    assert "untracked marker" in scope
    assert "ignored marker" not in scope
    assert "binary marker" not in scope


def test_staged_review_only_collects_index_changes(tmp_path):
    workspace = _repository(tmp_path)
    (tmp_path / "staged.py").write_text(
        "value = 'staged only marker'\n", encoding="utf-8"
    )
    _git(tmp_path, "add", "staged.py")
    (tmp_path / "unstaged.py").write_text(
        "value = 'excluded unstaged marker'\n", encoding="utf-8"
    )
    (tmp_path / "new.py").write_text(
        "value = 'excluded untracked marker'\n", encoding="utf-8"
    )

    scope = collect_review_scope(workspace, staged=True, base=None)

    assert "staged only marker" in scope
    assert "excluded unstaged marker" not in scope
    assert "excluded untracked marker" not in scope


def test_base_review_uses_merge_base_and_excludes_worktree(tmp_path):
    workspace = _repository(tmp_path)
    base = _git(tmp_path, "rev-parse", "HEAD")
    (tmp_path / "staged.py").write_text(
        "value = 'committed marker'\n", encoding="utf-8"
    )
    _git(tmp_path, "add", "staged.py")
    _git(tmp_path, "commit", "-qm", "feature change")
    (tmp_path / "unstaged.py").write_text(
        "value = 'excluded worktree marker'\n", encoding="utf-8"
    )

    scope = collect_review_scope(workspace, staged=False, base=base)

    assert "committed marker" in scope
    assert "excluded worktree marker" not in scope
    assert base[:12] in scope


def test_non_git_review_selects_whole_workspace_without_inventing_diff(tmp_path):
    (tmp_path / "app.py").write_text("print('hello')\n", encoding="utf-8")

    scope = collect_review_scope(Workspace(tmp_path), staged=False, base=None)

    assert "whole workspace" in scope.lower()
    assert "no diff" in scope.lower()


@pytest.mark.asyncio
async def test_review_defense_in_depth_rejects_hallucinated_edit(tmp_path):
    workspace = _repository(tmp_path)
    target = tmp_path / "staged.py"
    before = hashlib.sha256(target.read_bytes()).hexdigest()
    edit = ToolCall(
        "edit-1",
        "edit_file",
        json.dumps(
            {
                "path": "staged.py",
                "old_text": "value = 'base staged'",
                "new_text": "value = 'changed'",
                "expected_sha256": before,
            }
        ),
    )
    model = FakeModel(
        [assistant_turn(tool_calls=(edit,)), assistant_turn("No findings.")]
    )
    io = FakeIO()
    tools = LocalTools(workspace, PermissionPolicy(auto=True), io, allow_edit=False)
    definitions = tool_definitions(include_edit=False)
    agent = CodingAgent(model, io, definitions, tools.execute)

    result = await agent.run("Review the change.", review_prompt("test scope"))
    cache = tmp_path / ".pytest_cache"
    cache.mkdir()
    (cache / "state").write_text("permitted", encoding="utf-8")

    assert all(item["function"]["name"] != "edit_file" for item in definitions)
    assert io.tool_results[0].is_error
    assert "disabled" in io.tool_results[0].content.lower()
    assert hashlib.sha256(target.read_bytes()).hexdigest() == before
    assert result.status == "verified"
    assert ".pytest_cache" not in _git(tmp_path, "status", "--porcelain")


def test_review_prompt_requires_actionable_findings_without_a_quota():
    prompt = review_prompt("diff --git a/app.py b/app.py")
    lowered = prompt.lower()

    for field in ("severity", "file", "line", "impact", "suggested fix"):
        assert field in lowered
    assert "no findings" in lowered
    assert "do not invent" in lowered or "do not fill" in lowered


@pytest.mark.asyncio
async def test_review_cli_assembles_read_only_agent(monkeypatch, tmp_path):
    captured = {}

    class FakeDeepSeekClient:
        def __init__(self, api_key, model="deepseek-flash"):
            captured["api_key"] = api_key
            captured["model"] = model

    class FakeTools:
        def __init__(self, workspace, policy, io, *, allow_edit=True, **_kwargs):
            captured["allow_edit"] = allow_edit

        async def execute(self, _call):
            raise AssertionError("No tool call expected")

    class FakeAgent:
        def __init__(self, model, io, definitions, execute_tool, max_steps=30):
            captured["definitions"] = definitions
            captured["max_steps"] = max_steps

        async def run(
            self, task, system_prompt, *, workspace_summary=None
        ) -> AgentResult:
            captured["task"] = task
            captured["prompt"] = system_prompt
            captured["summary"] = workspace_summary
            return AgentResult("No findings.", "verified", (), None)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "secret-key")
    monkeypatch.setattr(cli, "DeepSeekClient", FakeDeepSeekClient)
    monkeypatch.setattr(cli, "LocalTools", FakeTools)
    monkeypatch.setattr(cli, "CodingAgent", FakeAgent)
    monkeypatch.setattr(
        cli,
        "collect_review_scope",
        lambda workspace, *, staged, base: "selected diff marker",
    )

    assert await cli.async_main(["review"]) == 0
    assert captured["allow_edit"] is False
    assert all(
        item["function"]["name"] != "edit_file" for item in captured["definitions"]
    )
    assert "selected diff marker" in captured["prompt"]
    assert captured["model"] == "deepseek-flash"
    assert captured["max_steps"] == 30
