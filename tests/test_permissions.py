import hashlib
import json
import os
import subprocess
from pathlib import Path

import pytest
from fakes import FakeIO

from coding_agent.agent import ToolCall
from coding_agent.configuration import PermissionRule
from coding_agent.permissions import ApprovalRequest, PermissionPolicy
from coding_agent.tools import (
    EditFileInput,
    ListFilesInput,
    LocalTools,
    ReadFileInput,
    RunCommandInput,
    SearchTextInput,
)
from coding_agent.workspace import Workspace


def _call(name: str, **arguments: object) -> ToolCall:
    return ToolCall("1", name, json.dumps(arguments))


def _link_directory(link: Path, target: Path) -> None:
    if os.name == "nt":
        subprocess.run(
            ["cmd", "/d", "/c", "mklink", "/J", str(link), str(target)],
            check=True,
            capture_output=True,
        )
    else:
        link.symlink_to(target, target_is_directory=True)


@pytest.mark.parametrize(
    ("name", "arguments", "decision"),
    [
        ("list_files", ListFilesInput(), "allow"),
        ("read_file", ReadFileInput(path="main.py"), "allow"),
        ("search_text", SearchTextInput(pattern="def"), "allow"),
        ("read_file", ReadFileInput(path="config/.ENV.local"), "ask"),
        ("read_file", ReadFileInput(path="keys/id_ed25519"), "ask"),
        ("read_file", ReadFileInput(path="keys/service.pem"), "ask"),
        ("read_file", ReadFileInput(path=".aws/credentials"), "ask"),
        ("edit_file", EditFileInput(path="main.py", old_text="", new_text=""), "ask"),
        ("run_command", RunCommandInput(command="echo ok", purpose="inspect"), "ask"),
    ],
)
def test_default_permissions(name, arguments, decision):
    assert PermissionPolicy().check(name, arguments) == decision


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("list_files", ListFilesInput(path="../outside")),
        ("read_file", ReadFileInput(path="../.env")),
        ("search_text", SearchTextInput(pattern="x", path="C:/outside")),
        ("edit_file", EditFileInput(path=".git/config", old_text="", new_text="")),
        ("edit_file", EditFileInput(path="missing/file", old_text="", new_text="")),
        ("run_command", RunCommandInput(command="echo ok", cwd="..", purpose="verify")),
        (
            "run_command",
            RunCommandInput(command="echo ok", cwd="missing", purpose="inspect"),
        ),
    ],
)
def test_auto_and_remembered_edits_cannot_override_workspace_denials(
    tmp_path, name, arguments
):
    policy = PermissionPolicy(auto=True)
    policy.remember_all_edits()
    assert policy.check(name, arguments, workspace=Workspace(tmp_path)) == "deny"


def test_auto_approves_operations_that_normally_ask():
    policy = PermissionPolicy(auto=True)
    assert policy.check("read_file", ReadFileInput(path=".env")) == "allow"
    assert (
        policy.check("edit_file", EditFileInput(path="file", old_text="", new_text=""))
        == "allow"
    )
    assert (
        policy.check(
            "run_command", RunCommandInput(command="echo ok", purpose="inspect")
        )
        == "allow"
    )


@pytest.mark.asyncio
async def test_remembered_edits_do_not_approve_sensitive_reads_or_commands(tmp_path):
    (tmp_path / ".env").write_text("example-value", encoding="utf-8")
    policy = PermissionPolicy()
    policy.remember_all_edits()
    io = FakeIO(approved=False)
    tools = LocalTools(Workspace(tmp_path), policy, io)

    edit = await tools.execute(
        _call("edit_file", path="new.txt", old_text="", new_text="new")
    )
    read = await tools.execute(_call("read_file", path=".env"))
    command = await tools.execute(
        _call("run_command", command="echo ok", purpose="inspect")
    )

    assert not edit.is_error
    assert (tmp_path / "new.txt").read_text(encoding="utf-8") == "new"
    assert read.is_error and "example-value" not in read.content
    assert command.is_error
    assert [request.tool_name for request in io.approval_requests] == [
        "read_file",
        "run_command",
    ]
    assert all(not request.can_remember for request in io.approval_requests)


@pytest.mark.asyncio
async def test_edit_approval_can_be_remembered(tmp_path):
    io = FakeIO()
    tools = LocalTools(Workspace(tmp_path), PermissionPolicy(), io)

    result = await tools.execute(
        _call("edit_file", path="new.txt", old_text="", new_text="new")
    )

    assert not result.is_error
    (request,) = io.approval_requests
    assert isinstance(request, ApprovalRequest) and request.can_remember
    assert "new.txt" in request.description


@pytest.mark.asyncio
async def test_command_approval_contains_exact_command_and_resolved_cwd(tmp_path):
    folder = tmp_path / "sub folder"
    folder.mkdir()
    command = 'echo "spaces and & shell syntax" > example.txt'
    io = FakeIO(approved=False)
    tools = LocalTools(Workspace(tmp_path), PermissionPolicy(), io)

    result = await tools.execute(
        _call("run_command", command=command, cwd="sub folder", purpose="verify")
    )

    assert result.is_error
    assert not (folder / "example.txt").exists()
    (request,) = io.approval_requests
    assert isinstance(request, ApprovalRequest)
    assert command in request.description
    assert str(folder.resolve()) in request.description
    assert not request.can_remember


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "call",
    [
        ToolCall("1", "edit_file", "{broken"),
        _call("edit_file", path="new.txt", old_text="", new_text="new", typo=True),
        _call(
            "edit_file",
            path="new.txt",
            old_text="",
            new_text="new",
            expected_sha256="bad",
        ),
        _call("unknown", path="new.txt", old_text="", new_text="new"),
    ],
)
async def test_dispatcher_rejects_invalid_calls_before_approval_or_side_effects(
    tmp_path, call
):
    io = FakeIO()
    tools = LocalTools(Workspace(tmp_path), PermissionPolicy(), io)

    assert (await tools.execute(call)).is_error
    assert io.approval_requests == []
    assert list(tmp_path.iterdir()) == []


@pytest.mark.asyncio
async def test_read_only_dispatcher_denies_hallucinated_edit_even_with_auto(tmp_path):
    io = FakeIO()
    tools = LocalTools(
        Workspace(tmp_path), PermissionPolicy(auto=True), io, allow_edit=False
    )

    result = await tools.execute(
        _call("edit_file", path="new.txt", old_text="", new_text="new")
    )

    assert result.is_error
    assert io.approval_requests == []
    assert not (tmp_path / "new.txt").exists()


@pytest.mark.asyncio
async def test_disabled_commands_cannot_be_enabled_by_project_rules(tmp_path):
    policy = PermissionPolicy(rules=[PermissionRule(tool="*", action="allow")])
    tools = LocalTools(
        Workspace(tmp_path), policy, FakeIO(), allow_edit=False, allow_command=False
    )
    result = await tools.execute(
        _call("run_command", command="echo ran > marker.txt", purpose="verify")
    )

    assert result.is_error and "disabled" in result.content.lower()
    assert not result.workspace_may_have_changed
    assert not (tmp_path / "marker.txt").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("call", "expected"),
    [
        (_call("list_files"), "hello.py"),
        (_call("read_file", path="hello.py"), "1: greeting"),
        (_call("search_text", pattern="greeting"), "hello.py:1:greeting"),
    ],
)
async def test_dispatcher_executes_read_tools_without_approval(
    tmp_path, call, expected
):
    (tmp_path / "hello.py").write_text("greeting\n", encoding="utf-8")
    io = FakeIO(approved=False)
    tools = LocalTools(Workspace(tmp_path), PermissionPolicy(), io)

    result = await tools.execute(call)

    assert not result.is_error
    assert expected in result.content
    assert io.approval_requests == []


@pytest.mark.asyncio
async def test_explicit_sensitive_search_requires_approval(tmp_path):
    (tmp_path / ".env").write_text("example-value", encoding="utf-8")
    io = FakeIO(approved=False)
    tools = LocalTools(Workspace(tmp_path), PermissionPolicy(), io)
    call = _call("search_text", pattern="example", path=".env")

    denied = await tools.execute(call)
    io.approved = True
    approved = await tools.execute(call)

    assert denied.is_error and "example-value" not in denied.content
    assert not approved.is_error and ".env:1:example-value" in approved.content
    assert [request.tool_name for request in io.approval_requests] == [
        "search_text",
        "search_text",
    ]
    assert all(not request.can_remember for request in io.approval_requests)


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", ["read_file", "search_text"])
async def test_approval_cannot_follow_a_retargeted_alias(tmp_path, tool_name):
    initial = tmp_path / "initial"
    replacement = tmp_path / "replacement"
    initial.mkdir()
    replacement.mkdir()
    (initial / ".env").write_text("value=initial", encoding="utf-8")
    (replacement / ".env").write_text("value=replacement", encoding="utf-8")
    alias = tmp_path / "alias"
    _link_directory(alias, initial)

    class RetargetOnApproval(FakeIO):
        async def approve(self, request: ApprovalRequest) -> bool:
            if os.name == "nt":
                alias.rmdir()
            else:
                alias.unlink()
            _link_directory(alias, replacement)
            return await super().approve(request)

    io = RetargetOnApproval()
    tools = LocalTools(Workspace(tmp_path), PermissionPolicy(), io)
    arguments = {"pattern": "value"} if tool_name == "search_text" else {}

    result = await tools.execute(_call(tool_name, path="alias/.env", **arguments))

    assert len(io.approval_requests) == 1
    assert result.is_error
    assert "value=replacement" not in result.content
    assert "value=initial" not in result.content


@pytest.mark.asyncio
async def test_edit_approval_cannot_follow_a_retargeted_alias(tmp_path):
    initial = tmp_path / "initial"
    replacement = tmp_path / "replacement"
    initial.mkdir()
    replacement.mkdir()
    content = b"value=shared\n"
    (initial / "settings.txt").write_bytes(content)
    (replacement / "settings.txt").write_bytes(content)
    alias = tmp_path / "alias"
    _link_directory(alias, initial)

    class RetargetOnApproval(FakeIO):
        async def approve(self, request: ApprovalRequest) -> bool:
            if os.name == "nt":
                alias.rmdir()
            else:
                alias.unlink()
            _link_directory(alias, replacement)
            return await super().approve(request)

    io = RetargetOnApproval()
    tools = LocalTools(Workspace(tmp_path), PermissionPolicy(), io)

    result = await tools.execute(
        _call(
            "edit_file",
            path="alias/settings.txt",
            old_text="value=shared",
            new_text="value=changed",
            expected_sha256=hashlib.sha256(content).hexdigest(),
        )
    )

    assert result.is_error
    assert (initial / "settings.txt").read_bytes() == content
    assert (replacement / "settings.txt").read_bytes() == content
