import json

import pytest
from fakes import FakeIO

from coding_agent.agent import ToolCall
from coding_agent.configuration import PermissionRule
from coding_agent.permissions import PermissionPolicy
from coding_agent.tools import LocalTools
from coding_agent.workspace import Workspace


@pytest.mark.asyncio
async def test_outline_extracts_nested_async_symbols_without_running_code(tmp_path):
    (tmp_path / "service.py").write_text(
        'raise RuntimeError("source must never execute")\n'
        "class Service:\n"
        '    """Application service."""\n'
        "    async def run(self, value: int = 1) -> str:\n"
        '        """Run one request."""\n'
        "        def normalize():\n"
        "            return str(value)\n"
        "        return normalize()\n",
        encoding="utf-8",
    )
    tools = LocalTools(Workspace(tmp_path), PermissionPolicy(), FakeIO())
    result = await tools.execute(
        ToolCall("outline", "get_file_outline", '{"path":"service.py"}')
    )
    assert not result.is_error
    records = json.loads(result.content)["symbols"]
    assert [(symbol["name"], symbol["line"]) for symbol in records] == [
        ("Service", 2),
        ("Service.run", 4),
        ("Service.run.normalize", 6),
    ]
    assert records[1]["kind"] == "async_function"
    assert "value: int" in records[1]["signature"]
    assert "=1" in records[1]["signature"].replace(" ", "")
    assert records[1]["doc"] == "Run one request."


@pytest.mark.asyncio
async def test_symbol_search_ranks_exact_names_and_refreshes_after_edits(tmp_path):
    path = tmp_path / "app.py"
    path.write_text("def runner(): pass\ndef run(): pass\n", encoding="utf-8")
    tools = LocalTools(Workspace(tmp_path), PermissionPolicy(), FakeIO())
    call = ToolCall("find", "find_symbols", '{"query":"run"}')
    result = await tools.execute(call)
    assert not result.is_error
    assert json.loads(result.content)["symbols"][0]["name"] == "run"
    path.write_text("def replaced(): pass\n", encoding="utf-8")
    result = await tools.execute(call)
    assert json.loads(result.content)["symbols"] == []


@pytest.mark.asyncio
async def test_symbol_search_skips_denied_files_and_continues_past_syntax_errors(
    tmp_path,
):
    (tmp_path / "private.py").write_text("def private_symbol(): pass", encoding="utf-8")
    (tmp_path / "public.py").write_text("def public_symbol(): pass", encoding="utf-8")
    (tmp_path / "broken.py").write_text("def broken(", encoding="utf-8")
    policy = PermissionPolicy(
        auto=True,
        rules=[PermissionRule(tool="read_file", path="private.py", action="deny")],
    )
    tools = LocalTools(Workspace(tmp_path), policy, FakeIO())
    result = await tools.execute(ToolCall("find", "find_symbols", '{"query":"symbol"}'))
    assert not result.is_error
    assert "public_symbol" in result.content and "private_symbol" not in result.content
    assert json.loads(result.content)["skipped_files"] == 1
    result = await tools.execute(
        ToolCall("outline", "get_file_outline", '{"path":"private.py"}')
    )
    assert result.is_error


@pytest.mark.asyncio
async def test_explicit_outline_and_symbol_search_respect_read_approval(tmp_path):
    (tmp_path / "app.py").write_text("def approved_symbol(): pass", encoding="utf-8")
    io = FakeIO()
    policy = PermissionPolicy(
        auto=True, rules=[PermissionRule(tool="read_file", path="app.py", action="ask")]
    )
    tools = LocalTools(Workspace(tmp_path), policy, io)
    outline = await tools.execute(
        ToolCall("outline", "get_file_outline", '{"path":"app.py"}')
    )
    search = await tools.execute(
        ToolCall("find", "find_symbols", '{"query":"approved","path":"app.py"}')
    )
    assert not outline.is_error and not search.is_error
    assert "approved_symbol" in search.content
    assert len(io.approval_requests) == 2


@pytest.mark.asyncio
async def test_outline_reports_syntax_location_and_blocks_private_state(tmp_path):
    (tmp_path / "broken.py").write_text("def broken(\n", encoding="utf-8")
    tools = LocalTools(Workspace(tmp_path), PermissionPolicy(), FakeIO())
    broken = await tools.execute(
        ToolCall("outline", "get_file_outline", '{"path":"broken.py"}')
    )
    assert broken.is_error and "line 1" in broken.content
    state = await tools.execute(
        ToolCall(
            "outline", "get_file_outline", '{"path":".coding-agent/state/data.py"}'
        )
    )
    assert state.is_error


@pytest.mark.asyncio
async def test_search_reports_per_file_symbol_truncation(tmp_path):
    (tmp_path / "many.py").write_text(
        "\n".join(f"def symbol_{i}(): pass" for i in range(1001)), encoding="utf-8"
    )
    tools = LocalTools(Workspace(tmp_path), PermissionPolicy(), FakeIO())
    result = await tools.execute(
        ToolCall("find", "find_symbols", '{"query":"symbol_1000"}')
    )
    data = json.loads(result.content)
    assert not result.is_error
    assert not data["symbols"]
    assert data["truncated"]
