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
    (tmp_path / "unstaged.py").write_text("value = 'base unstaged'\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "initial")
    return Workspace(tmp_path)


def test_default_review_collects_staged_unstaged_and_untracked_text(tmp_path):
    workspace = _repository(tmp_path)
    (tmp_path / "staged.py").write_text("value = 'staged marker'\n", encoding="utf-8")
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


@pytest.mark.parametrize("mode", ["default", "staged", "base"])
def test_subdirectory_review_uses_workspace_paths_for_diff_and_permissions(
    tmp_path, mode
):
    _repository(tmp_path)
    project = tmp_path / "app"
    project.mkdir()
    public = project / "public.py"
    public.write_text("index marker\n", encoding="utf-8")
    (project / "private.py").write_text("restricted marker\n", encoding="utf-8")
    (tmp_path / "outside.py").write_text("outside marker\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    if mode == "base":
        _git(tmp_path, "commit", "-qm", "add project")
    public.write_text("working tree marker\n", encoding="utf-8")
    (project / "new.py").write_text("untracked marker\n", encoding="utf-8")
    settings = project / ".coding-agent"
    settings.mkdir()
    (settings / "settings.toml").write_text(
        '[[permissions]]\ntool="read_file"\npath="private.py"\naction="deny"\n',
        encoding="utf-8",
    )

    scope = collect_review_scope(
        Workspace(project),
        staged=mode == "staged",
        base="HEAD~1" if mode == "base" else None,
    )

    assert "public.py" in scope and "app/public.py" not in scope
    assert "private.py" in scope and "restricted marker" not in scope
    assert "outside.py" not in scope and "outside marker" not in scope
    assert ("working tree marker" in scope) == (mode == "default")
    assert ("untracked marker" in scope) == (mode == "default")
    assert ("index marker" in scope) == (mode != "default")


def test_non_git_review_selects_whole_workspace_without_inventing_diff(tmp_path):
    (tmp_path / "app.py").write_text("print('hello')\n", encoding="utf-8")

    scope = collect_review_scope(Workspace(tmp_path), staged=False, base=None)

    assert "whole workspace" in scope.lower()
    assert "no diff" in scope.lower()


@pytest.mark.parametrize(("staged", "base"), [(True, None), (False, "main")])
def test_explicit_git_scope_fails_outside_a_repository(tmp_path, staged, base):
    with pytest.raises(RuntimeError, match="Git"):
        collect_review_scope(Workspace(tmp_path), staged=staged, base=base)


def test_default_review_redacts_untracked_sensitive_file_before_prompt(tmp_path):
    workspace = _repository(tmp_path)
    marker = "DEFAULT_REVIEW_SECRET_MARKER"
    (tmp_path / ".env").write_text(f"TOKEN={marker}\n", encoding="utf-8")

    prompt = review_prompt(collect_review_scope(workspace, staged=False, base=None))

    assert marker not in prompt
    assert ".env" in prompt
    assert "sensitive" in prompt.lower()


def test_staged_review_redacts_sensitive_tracked_diff_before_prompt(tmp_path):
    workspace = _repository(tmp_path)
    target = tmp_path / "credentials.json"
    target.write_text('{"token":"base"}\n', encoding="utf-8")
    _git(tmp_path, "add", "credentials.json")
    _git(tmp_path, "commit", "-qm", "add credentials")
    marker = "STAGED_REVIEW_SECRET_MARKER"
    target.write_text(f'{{"token":"{marker}"}}\n', encoding="utf-8")
    _git(tmp_path, "add", "credentials.json")

    prompt = review_prompt(collect_review_scope(workspace, staged=True, base=None))

    assert marker not in prompt
    assert "credentials.json" in prompt
    assert "sensitive" in prompt.lower()


def test_base_review_redacts_sensitive_committed_diff_before_prompt(tmp_path):
    workspace = _repository(tmp_path)
    base = _git(tmp_path, "rev-parse", "HEAD")
    marker = "BASE_REVIEW_SECRET_MARKER"
    (tmp_path / "credentials.json").write_text(
        f'{{"token":"{marker}"}}\n', encoding="utf-8"
    )
    _git(tmp_path, "add", "credentials.json")
    _git(tmp_path, "commit", "-qm", "add credentials")

    prompt = review_prompt(collect_review_scope(workspace, staged=False, base=base))

    assert marker not in prompt
    assert "credentials.json" in prompt
    assert "sensitive" in prompt.lower()


def test_review_redacts_both_sides_when_sensitive_file_is_renamed(tmp_path):
    workspace = _repository(tmp_path)
    marker = "RENAMED_REVIEW_SECRET_MARKER"
    source = tmp_path / ".env"
    source.write_text(f"TOKEN={marker}\n", encoding="utf-8")
    _git(tmp_path, "add", ".env")
    _git(tmp_path, "commit", "-qm", "add environment file")
    _git(tmp_path, "mv", ".env", "config.txt")

    prompt = review_prompt(collect_review_scope(workspace, staged=False, base=None))

    assert marker not in prompt
    assert ".env" in prompt and "config.txt" in prompt


def test_staged_scope_uses_index_when_same_file_has_unstaged_fix(tmp_path):
    workspace = _repository(tmp_path)
    target = tmp_path / "staged.py"
    target.write_text("value = 'staged defect marker'\n", encoding="utf-8")
    _git(tmp_path, "add", "staged.py")
    target.write_text("value = 'unstaged fix marker'\n", encoding="utf-8")

    scope = collect_review_scope(workspace, staged=True, base=None)

    assert "staged defect marker" in scope
    assert "unstaged fix marker" not in scope


def test_review_scope_bounds_large_tracked_diff(tmp_path):
    workspace = _repository(tmp_path)
    target = tmp_path / "large.txt"
    target.write_text("a" * 200_000 + "\n", encoding="utf-8")
    _git(tmp_path, "add", "large.txt")
    _git(tmp_path, "commit", "-qm", "add large file")
    target.write_text("b" * 200_000 + "\n", encoding="utf-8")

    scope = collect_review_scope(workspace, staged=False, base=None)

    assert len(scope.encode("utf-8")) <= 128 * 1024
    assert "omitted" in scope.lower()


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


def test_review_omits_configured_denied_file_contents_including_renames(tmp_path):
    _git(tmp_path, "init")
    _git(tmp_path, "config", "user.email", "test@example.com")
    _git(tmp_path, "config", "user.name", "Test")
    original = "".join(f"withheld-source-evidence-{index}\n" for index in range(30))
    (tmp_path / "private.txt").write_text(original, encoding="utf-8")
    _git(tmp_path, "add", "private.txt")
    _git(tmp_path, "commit", "-m", "initial")
    _git(tmp_path, "mv", "private.txt", "public.txt")
    (tmp_path / "public.txt").write_text(
        original.replace("evidence-0", "evidence-edited", 1), encoding="utf-8"
    )
    _git(tmp_path, "add", "public.txt")
    directory = tmp_path / ".coding-agent"
    directory.mkdir()
    (directory / "settings.toml").write_text(
        '[[permissions]]\ntool="read_file"\npath="private.txt"\naction="deny"\n',
        encoding="utf-8",
    )
    scope = collect_review_scope(Workspace(tmp_path), staged=True, base=None)
    assert "withheld-source-evidence" not in scope
    assert "public.txt" in scope and "private.txt" in scope


def test_review_filtered_file_names_are_literal_git_pathspecs(tmp_path):
    _git(tmp_path, "init")
    _git(tmp_path, "config", "user.email", "test@example.com")
    _git(tmp_path, "config", "user.name", "Test")
    for name in ("public[1].txt", "public1.txt"):
        (tmp_path / name).write_text("original\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "initial")
    (tmp_path / "public[1].txt").write_text("permitted evidence\n", encoding="utf-8")
    (tmp_path / "public1.txt").write_text("restricted evidence\n", encoding="utf-8")
    directory = tmp_path / ".coding-agent"
    directory.mkdir()
    (directory / "settings.toml").write_text(
        '[[permissions]]\ntool="read_file"\npath="public1.txt"\naction="deny"\n',
        encoding="utf-8",
    )
    scope = collect_review_scope(Workspace(tmp_path), staged=False, base=None)
    assert "permitted evidence" in scope
    assert "restricted evidence" not in scope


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
        def __init__(
            self, model, io, definitions, execute_tool, max_steps=30, **kwargs
        ):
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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "arguments", [["review", "--staged"], ["review", "--base", "main"]]
)
async def test_scoped_review_does_not_expose_dirty_worktree_tools(
    monkeypatch, tmp_path, arguments
):
    captured = {}

    class FakeDeepSeekClient:
        def __init__(self, api_key, model="deepseek-flash"):
            pass

    class FakeTools:
        def __init__(self, workspace, policy, io, *, allow_edit=True, **_kwargs):
            pass

        async def execute(self, _call):
            raise AssertionError("Scoped review must not execute worktree tools")

    class FakeAgent:
        def __init__(
            self, model, io, definitions, execute_tool, max_steps=30, **kwargs
        ):
            captured["definitions"] = definitions

        async def run(
            self, task, system_prompt, *, workspace_summary=None
        ) -> AgentResult:
            captured["prompt"] = system_prompt
            return AgentResult("No findings.", "verified", (), None)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "secret-key")
    monkeypatch.setattr(cli, "DeepSeekClient", FakeDeepSeekClient)
    monkeypatch.setattr(cli, "LocalTools", FakeTools)
    monkeypatch.setattr(cli, "CodingAgent", FakeAgent)
    monkeypatch.setattr(
        cli,
        "collect_review_scope",
        lambda workspace, *, staged, base: "authoritative selected diff",
    )

    assert await cli.async_main(arguments) == 0
    assert captured["definitions"] == []
    assert "workspace tools are disabled" in captured["prompt"].lower()
