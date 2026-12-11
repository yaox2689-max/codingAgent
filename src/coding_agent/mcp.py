from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import subprocess
from typing import Any

from coding_agent.agent import ToolResult
from coding_agent.configuration import MCPServer
from coding_agent.context import truncate_utf8_for_model
from coding_agent.tools._windows import CREATE_SUSPENDED, WindowsJob
from coding_agent.tools.command import _cleanup_process, _wait_for_cleanup
from coding_agent.workspace import Workspace


class MCPError(RuntimeError):
    pass


class MCPClient:
    def __init__(self, name: str, server: MCPServer, workspace: Workspace) -> None:
        self.name = name
        self.server = server
        self.workspace = workspace
        self.process: asyncio.subprocess.Process | None = None
        self._job: WindowsJob | None = None
        self._sequence = 0
        self._tools: dict[str, str] = {}
        self._lock = asyncio.Lock()

    async def connect(self) -> list[dict[str, Any]]:
        cwd = self.workspace.resolve(self.server.cwd)
        self._job = WindowsJob().__enter__() if os.name == "nt" else None
        launching = asyncio.create_task(
            asyncio.create_subprocess_exec(
                self.server.command,
                *self.server.args,
                cwd=cwd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                limit=1024 * 1024,
                creationflags=(subprocess.CREATE_NEW_PROCESS_GROUP | CREATE_SUSPENDED)
                if os.name == "nt"
                else 0,
            )
        )
        try:
            try:
                self.process = await asyncio.shield(launching)
            except asyncio.CancelledError:
                self.process = await launching
                raise
            if self._job is not None:
                self._job.start(self.process.pid)
            initialized = await self._request(
                "initialize",
                {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {},
                    "clientInfo": {"name": "coding-agent", "version": "0.1.0"},
                },
            )
            if initialized.get("protocolVersion") not in {
                "2025-11-25",
                "2025-06-18",
                "2025-03-26",
                "2024-11-05",
            }:
                raise MCPError("MCP server negotiated an unsupported protocol version.")
            await self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
            definitions = []
            params: dict[str, Any] = {}
            seen_cursors: set[str] = set()
            for _ in range(20):
                result = await self._request("tools/list", params)
                tools = result.get("tools")
                if not isinstance(tools, list):
                    raise MCPError("MCP tool list is invalid.")
                for tool in tools:
                    if not isinstance(tool, dict):
                        raise MCPError("MCP tool descriptor is invalid.")
                    name = tool.get("name")
                    schema = tool.get("inputSchema")
                    if (
                        not isinstance(name, str)
                        or not isinstance(schema, dict)
                        or schema.get("type") != "object"
                    ):
                        raise MCPError("MCP tool descriptor is invalid.")
                    public = self._tool_name(name)
                    if public in self._tools or len(self._tools) >= 128:
                        raise MCPError("Duplicate or excessive MCP tools.")
                    self._tools[public] = name
                    definitions.append(
                        {
                            "type": "function",
                            "function": {
                                "name": public,
                                "description": str(tool.get("description", name))[
                                    :2000
                                ],
                                "parameters": schema,
                            },
                        }
                    )
                cursor = result.get("nextCursor")
                if not cursor:
                    return definitions
                if not isinstance(cursor, str) or cursor in seen_cursors:
                    raise MCPError("MCP tool pagination is invalid.")
                seen_cursors.add(cursor)
                params = {"cursor": cursor}
            raise MCPError("MCP tool pagination exceeded the page limit.")
        except BaseException:
            await self.close()
            raise

    def _tool_name(self, name: str) -> str:
        prefix = re.sub(r"[^A-Za-z0-9_-]", "_", self.name)[:16]
        suffix = re.sub(r"[^A-Za-z0-9_-]", "_", name)[:24]
        digest = hashlib.sha256(f"{self.name}/{name}".encode()).hexdigest()[:8]
        return f"mcp__{prefix}__{suffix}_{digest}"

    async def call(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        original = self._tools.get(name)
        if original is None:
            raise MCPError("Unknown MCP tool.")
        try:
            result = await self._request(
                "tools/call", {"name": original, "arguments": arguments}
            )
            content = truncate_utf8_for_model(
                json.dumps(result, ensure_ascii=False), 64 * 1024
            )[0]
            return ToolResult(
                content,
                is_error=bool(result.get("isError")),
                workspace_may_have_changed=True,
            )
        except (MCPError, OSError, TimeoutError, ValueError):
            await self.close()
            return ToolResult(
                "MCP tool failed or timed out. Inspect side effects before retrying.",
                is_error=True,
                workspace_may_have_changed=True,
            )

    async def _send(self, value: dict[str, Any]) -> None:
        if self.process is None or self.process.stdin is None:
            raise MCPError("MCP server is disconnected.")
        data = json.dumps(value, ensure_ascii=False).encode("utf-8")
        if len(data) > 1024 * 1024:
            raise MCPError("MCP message exceeds the size limit.")
        self.process.stdin.write(data + b"\n")
        await self.process.stdin.drain()

    async def _request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        async with self._lock, asyncio.timeout(self.server.timeout_seconds):
            self._sequence += 1
            identifier = self._sequence
            await self._send(
                {"jsonrpc": "2.0", "id": identifier, "method": method, "params": params}
            )
            if self.process is None or self.process.stdout is None:
                raise MCPError("MCP server is disconnected.")
            for _ in range(200):
                line = await self.process.stdout.readline()
                if not line:
                    raise MCPError("MCP server closed its output.")
                message = json.loads(line)
                if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
                    raise MCPError("Invalid MCP response.")
                if "method" in message:
                    if "id" in message:
                        answer = (
                            {"result": {}}
                            if message["method"] == "ping"
                            else {
                                "error": {
                                    "code": -32601,
                                    "message": "Client capability is unavailable",
                                },
                            }
                        )
                        await self._send(
                            {"jsonrpc": "2.0", "id": message["id"], **answer}
                        )
                    continue
                if message.get("id") != identifier:
                    raise MCPError("MCP response ID does not match the request.")
                if "error" in message or not isinstance(message.get("result"), dict):
                    raise MCPError("MCP server returned an error.")
                return message["result"]
            raise MCPError("Excessive MCP notifications.")

    async def close(self) -> None:
        try:
            if self.process is not None:
                await _wait_for_cleanup(
                    asyncio.create_task(_cleanup_process(self.process, self._job))
                )
        finally:
            if self._job is not None:
                self._job.close()
                self._job = None
