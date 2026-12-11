import json
import sys

import pytest

from coding_agent.configuration import MCPServer
from coding_agent.mcp import MCPClient, MCPError
from coding_agent.workspace import Workspace


@pytest.mark.asyncio
async def test_stdio_initialize_paginated_discovery_and_call(tmp_path):
    script = tmp_path / "server.py"
    script.write_text(
        """import json, sys
for line in sys.stdin:
    value = json.loads(line)
    method = value["method"]
    if "id" not in value:
        continue
    if method == "initialize":
        result = {"protocolVersion":"2025-11-25", "capabilities":{"tools":{}}, "serverInfo":{"name":"test","version":"1"}}
    elif method == "tools/list":
        if "cursor" not in value.get("params", {}):
            result = {"tools":[],"nextCursor":"page2"}
        else:
            result = {"tools":[{"name":"echo","description":"Echo input","inputSchema":{"type":"object","properties":{"text":{"type":"string"}}}}]}
    else:
        result = {"content":[{"type":"text","text":value["params"]["arguments"]["text"]}]}
    print(json.dumps({"jsonrpc":"2.0","id":value["id"],"result":result}), flush=True)
""",
        encoding="utf-8",
    )
    client = MCPClient(
        "local",
        MCPServer(command=sys.executable, args=[str(script)]),
        Workspace(tmp_path),
    )
    try:
        definitions = await client.connect()
        assert definitions[0]["function"]["name"].startswith("mcp__local__")
        result = await client.call(
            definitions[0]["function"]["name"], {"text": "hello"}
        )
        assert json.loads(result.content)["content"][0]["text"] == "hello"
        assert result.workspace_may_have_changed
    finally:
        await client.close()
    assert client.process is not None and client.process.returncode is not None


@pytest.mark.asyncio
async def test_hung_mcp_startup_times_out_and_reaps_its_process(tmp_path):
    script = tmp_path / "hung.py"
    script.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
    client = MCPClient(
        "hung",
        MCPServer(command=sys.executable, args=[str(script)], timeout_seconds=1),
        Workspace(tmp_path),
    )
    with pytest.raises(TimeoutError):
        await client.connect()
    assert client.process is not None and client.process.returncode is not None


@pytest.mark.asyncio
async def test_invalid_tool_descriptor_fails_concisely_and_closes_process(tmp_path):
    script = tmp_path / "invalid.py"
    script.write_text(
        """import json, sys
for line in sys.stdin:
    msg=json.loads(line)
    if "id" not in msg: continue
    result = {"protocolVersion":"2025-11-25"} if msg["method"]=="initialize" else {"tools":[1]}
    print(json.dumps({"jsonrpc":"2.0","id":msg["id"],"result":result}),flush=True)
""",
        encoding="utf-8",
    )
    client = MCPClient(
        "invalid",
        MCPServer(command=sys.executable, args=[str(script)]),
        Workspace(tmp_path),
    )
    with pytest.raises(MCPError, match="descriptor"):
        await client.connect()
    assert client.process is not None and client.process.returncode is not None
