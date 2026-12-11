import json

import pytest
from fakes import FakeIO

from coding_agent import configuration
from coding_agent.agent import ToolCall
from coding_agent.permissions import PermissionPolicy
from coding_agent.tools import LocalTools, ReadFileInput, RunCommandInput
from coding_agent.workspace import Workspace


def test_project_context_loads_root_and_nested_instructions_and_skills(tmp_path):
    (tmp_path / "AGENTS.md").write_text("Run pytest after edits.", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src/AGENTS.md").write_text("Use typed Python.", encoding="utf-8")
    skill = tmp_path / ".agents/skills/review"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: review\ndescription: Review a change\n---\nInspect $ARGUMENTS.",
        encoding="utf-8",
    )
    context = configuration.ProjectContext(Workspace(tmp_path))
    assert "Run pytest" in context.instructions_for(".")
    assert "Use typed Python" in context.instructions_for("src/app.py")
    assert "Use typed Python" not in context.instructions_for("README.md")
    assert "Review a change" in context.skill_catalog()
    assert "Inspect app.py." in context.load_skill("review", "app.py")
    with pytest.raises(ValueError):
        context.load_skill("../review")


def test_permission_rules_use_deny_ask_allow_precedence_even_in_auto_mode(tmp_path):
    directory = tmp_path / ".coding-agent"
    directory.mkdir()
    (directory / "settings.toml").write_text(
        '[[permissions]]\ntool = "run_command"\ncommand = "*"\naction = "allow"\n'
        '[[permissions]]\ntool = "run_command"\ncommand = "*delete*"\naction = "deny"\n'
        '[[permissions]]\ntool = "read_file"\npath = "private/*"\naction = "deny"\n',
        encoding="utf-8",
    )
    workspace = Workspace(tmp_path)
    settings = configuration.load_settings(workspace)
    policy = PermissionPolicy(auto=True, rules=settings.permissions)
    assert (
        policy.check(
            "run_command",
            RunCommandInput(command="delete files", purpose="inspect"),
            workspace=workspace,
        )
        == "deny"
    )
    assert (
        policy.check(
            "run_command",
            RunCommandInput(command="echo hello", purpose="inspect"),
            workspace=workspace,
        )
        == "allow"
    )
    assert (
        policy.check(
            "read_file",
            ReadFileInput(path="private/token.txt"),
            workspace=workspace,
        )
        == "deny"
    )


@pytest.mark.asyncio
async def test_deny_rules_filter_recursive_search_and_direct_reads(tmp_path):
    (tmp_path / "private").mkdir()
    (tmp_path / "private/token.txt").write_text("secretneedle", encoding="utf-8")
    (tmp_path / "public.txt").write_text("publicneedle", encoding="utf-8")
    rules = [configuration.PermissionRule(tool="*", path="private/*", action="deny")]
    tools = LocalTools(Workspace(tmp_path), PermissionPolicy(rules=rules), FakeIO())
    result = await tools.execute(
        ToolCall("read", "read_file", '{"path":"private/token.txt"}')
    )
    assert result.is_error
    result = await tools.execute(
        ToolCall("search", "search_text", json.dumps({"pattern": "needle"}))
    )
    assert "publicneedle" in result.content
    assert "secretneedle" not in result.content


def test_state_paths_are_unavailable_to_file_tools(tmp_path):
    workspace = Workspace(tmp_path)
    with pytest.raises(ValueError):
        workspace.resolve(".coding-agent/state/sessions.json")


def test_invalid_settings_fail_with_a_concise_error(tmp_path):
    directory = tmp_path / ".coding-agent"
    directory.mkdir()
    (directory / "settings.toml").write_text(
        'context_budget_chars = "bad"', encoding="utf-8"
    )
    with pytest.raises(ValueError, match="settings"):
        configuration.load_settings(Workspace(tmp_path))


@pytest.mark.asyncio
async def test_explicit_ask_can_approve_a_direct_search_and_directory_listing(tmp_path):
    (tmp_path / "app.txt").write_text("needle", encoding="utf-8")
    rules = [configuration.PermissionRule(tool="*", action="ask")]
    io = FakeIO()
    tools = LocalTools(
        Workspace(tmp_path), PermissionPolicy(auto=True, rules=rules), io
    )
    listing = await tools.execute(ToolCall("list", "list_files", "{}"))
    search = await tools.execute(
        ToolCall("search", "search_text", '{"pattern":"needle","path":"app.txt"}')
    )
    assert not listing.is_error and "app.txt" in listing.content
    assert not search.is_error and "needle" in search.content
    assert len(io.approval_requests) == 2


def test_project_instructions_and_catalog_obey_read_denials(tmp_path):
    (tmp_path / "AGENTS.md").write_text("withheld instruction", encoding="utf-8")
    skill = tmp_path / ".agents/skills/private"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("description: withheld skill", encoding="utf-8")
    policy = PermissionPolicy(
        rules=[configuration.PermissionRule(tool="read_file", path="*", action="deny")]
    )
    context = configuration.ProjectContext(Workspace(tmp_path), policy)
    assert "withheld instruction" not in context.instructions_for(".")
    assert "withheld skill" not in context.skill_catalog()
