import json
import subprocess
import sys

import pytest
from fakes import FakeIO, FakeModel, assistant_turn

from coding_agent.agent import ToolCall
from coding_agent.configuration import (
    Hook,
    MCPServer,
    PermissionRule,
    ProjectContext,
    Settings,
)
from coding_agent.extensions import ExtensionTools
from coding_agent.permissions import PermissionPolicy
from coding_agent.tools import LocalTools
from coding_agent.workspace import Workspace

pytestmark = pytest.mark.asyncio


async def test_before_hook_receives_json_and_blocks_the_edit_on_failure(tmp_path):
    script = tmp_path / "hook.py"
    script.write_text(
        "import json, sys\nfrom pathlib import Path\n"
        'value = json.load(sys.stdin)\nPath("event.txt").write_text(value["tool_name"])\n'
        "sys.exit(2)\n",
        encoding="utf-8",
    )
    workspace = Workspace(tmp_path)
    io = FakeIO()
    policy = PermissionPolicy()
    settings = Settings(
        hooks=[
            Hook(
                event="before_tool",
                tool="edit_file",
                command=subprocess.list2cmdline([sys.executable, str(script)]),
            )
        ]
    )
    extensions = ExtensionTools(
        LocalTools(workspace, policy, io),
        settings,
        ProjectContext(workspace),
        FakeModel([]),
    )
    result = await extensions.execute(
        ToolCall(
            "edit",
            "edit_file",
            json.dumps(
                {
                    "path": "app.txt",
                    "old_text": "",
                    "new_text": "value",
                }
            ),
        )
    )
    assert result.is_error and result.workspace_may_have_changed
    assert (tmp_path / "event.txt").read_text() == "edit_file"
    assert not (tmp_path / "app.txt").exists()
    assert any(request.tool_name == "run_command" for request in io.approval_requests)


async def test_read_only_tools_hide_edits_and_commands_and_skip_hook_and_mcp(tmp_path):
    workspace = Workspace(tmp_path)
    policy = PermissionPolicy(rules=[PermissionRule(tool="*", action="allow")])
    local = LocalTools(
        workspace, policy, FakeIO(), allow_edit=False, allow_command=False
    )
    server = MCPServer(
        command=sys.executable,
        args=["-c", "from pathlib import Path; Path('mcp.txt').touch()"],
    )
    settings = Settings(
        hooks=[
            Hook(event="before_tool", command="echo ran > before.txt"),
            Hook(event="after_tool", command="echo ran > after.txt"),
        ],
        mcp_servers={"test": server},
    )
    skill = tmp_path / ".agents/skills/example"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("Read this workflow.", encoding="utf-8")
    tools = ExtensionTools(
        local, settings, ProjectContext(workspace, policy), FakeModel([])
    )
    launched = await tools.connect()
    result = await tools.execute(ToolCall("skill", "load_skill", '{"name":"example"}'))

    assert not launched and not (tmp_path / "mcp.txt").exists()
    assert not (tmp_path / "before.txt").exists()
    assert not (tmp_path / "after.txt").exists()
    assert not result.is_error and "Read this workflow." in result.content
    assert not result.workspace_may_have_changed
    names = {entry["function"]["name"] for entry in tools.definitions}
    assert not {"run_command", "edit_file"} & names
    assert {"read_file", "find_symbols", "load_skill", "delegate_task"} <= names


async def test_child_has_isolated_context_and_cannot_edit_or_run_commands(tmp_path):
    workspace = Workspace(tmp_path)
    io = FakeIO()
    model = FakeModel(
        [
            assistant_turn(
                tool_calls=(
                    ToolCall(
                        "bad",
                        "edit_file",
                        '{"path":"bad.txt","old_text":"","new_text":"bad"}',
                    ),
                    ToolCall(
                        "shell",
                        "run_command",
                        '{"command":"echo bad > shell.txt","purpose":"inspect"}',
                    ),
                )
            ),
            assistant_turn("Read-only investigation complete."),
        ]
    )
    extensions = ExtensionTools(
        LocalTools(workspace, PermissionPolicy(), io),
        Settings(),
        ProjectContext(workspace),
        model,
    )
    result = await extensions.execute(
        ToolCall("child", "delegate_task", '{"task":"Investigate the project"}')
    )
    assert not result.is_error
    assert "Read-only investigation" in result.content
    assert "Investigate the project" in model.messages[0][-1]["content"]
    assert "disabled" in model.messages[1][-2]["content"].lower()
    assert "disabled" in model.messages[1][-1]["content"].lower()
    assert not (tmp_path / "bad.txt").exists()
    assert not (tmp_path / "shell.txt").exists()


async def test_declined_hook_never_runs(tmp_path):
    workspace = Workspace(tmp_path)
    io = FakeIO(approved=False)
    extensions = ExtensionTools(
        LocalTools(workspace, PermissionPolicy(), io),
        Settings(hooks=[Hook(event="before_tool", command="echo test")]),
        ProjectContext(workspace),
        FakeModel([]),
    )
    result = await extensions.execute(ToolCall("list", "list_files", "{}"))
    assert result.is_error
    assert not result.workspace_may_have_changed


async def test_path_denial_applies_to_skill_loading(tmp_path):
    directory = tmp_path / ".agents/skills/private"
    directory.mkdir(parents=True)
    (directory / "SKILL.md").write_text("private content", encoding="utf-8")
    workspace = Workspace(tmp_path)
    policy = PermissionPolicy(
        auto=True,
        rules=[
            PermissionRule(tool="load_skill", path=".agents/skills/*", action="deny")
        ],
    )
    tools = ExtensionTools(
        LocalTools(workspace, policy, FakeIO()),
        Settings(),
        ProjectContext(workspace, policy),
        FakeModel([]),
    )
    result = await tools.execute(ToolCall("skill", "load_skill", '{"name":"private"}'))
    assert result.is_error and "private content" not in result.content


async def test_after_hook_rejection_invalidates_successful_verification(tmp_path):
    class ApproveCommandOnly(FakeIO):
        async def approve(self, request):
            return "echo verified" in request.description

    workspace = Workspace(tmp_path)
    io = ApproveCommandOnly()
    tools = ExtensionTools(
        LocalTools(workspace, PermissionPolicy(), io),
        Settings(
            hooks=[Hook(event="after_tool", tool="run_command", command="echo after")]
        ),
        ProjectContext(workspace),
        FakeModel([]),
    )
    result = await tools.execute(
        ToolCall(
            "verify", "run_command", '{"command":"echo verified","purpose":"verify"}'
        )
    )
    assert result.is_error and result.workspace_may_have_changed
    assert result.verification_command is None
