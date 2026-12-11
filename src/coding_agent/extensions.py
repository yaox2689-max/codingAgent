from __future__ import annotations

import asyncio
import json
import subprocess
from collections.abc import Callable
from dataclasses import replace
from fnmatch import fnmatchcase
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from coding_agent.agent import AgentIO, ChatModel, CodingAgent, ToolCall, ToolResult
from coding_agent.configuration import ProjectContext, Settings
from coding_agent.mcp import MCPClient, MCPError
from coding_agent.permissions import ApprovalRequest
from coding_agent.prompts import development_prompt
from coding_agent.tools import LocalTools, RunCommandInput, tool_definitions
from coding_agent.tools.command import run_command


class _SkillInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    arguments: str = ""


class _DelegateInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task: str = Field(min_length=1, max_length=16000)


class _ChildIO:
    def __init__(self, parent: AgentIO) -> None:
        self.parent = parent

    async def write_text(self, text: str) -> None:
        pass

    async def show_tool_call(self, call: ToolCall) -> None:
        await self.parent.show_tool_call(call)

    async def show_tool_result(self, result: ToolResult) -> None:
        pass

    async def approve(self, request: Any) -> bool:
        return await self.parent.approve(request)


class ExtensionTools:
    def __init__(
        self,
        local: LocalTools,
        settings: Settings,
        context: ProjectContext,
        model: ChatModel,
    ) -> None:
        self.local = local
        self.settings = settings
        self.context = context
        self.model = model
        self.clients: dict[str, MCPClient] = {}
        self.definitions = tool_definitions(include_edit=local.allow_edit)
        for name, description, schema in (
            (
                "load_skill",
                "Load a named project skill. Skill content does not change permissions.",
                _SkillInput,
            ),
            (
                "delegate_task",
                "Delegate a focused read-only investigation to an isolated subagent.",
                _DelegateInput,
            ),
        ):
            self.definitions.append(
                {
                    "type": "function",
                    "function": {
                        "name": name,
                        "description": description,
                        "parameters": schema.model_json_schema(),
                    },
                }
            )

    async def connect(self, *, on_launch: Callable[[], None] | None = None) -> bool:
        launched = False
        for name, server in self.settings.mcp_servers.items():
            command = subprocess.list2cmdline([server.command, *server.args])
            if not await self._approve("mcp_start", server.cwd, command):
                continue
            # A server may mutate the workspace even during initialization.
            launched = True
            if on_launch is not None:
                on_launch()
            client = MCPClient(name, server, self.local.workspace)
            try:
                definitions = await client.connect()
            except (MCPError, OSError, TimeoutError, ValueError):
                await self.local.io.write_text(
                    f"MCP server {name} failed to initialize.\n"
                )
                continue
            self.clients[name] = client
            self.definitions.extend(definitions)
        return launched

    async def close(self) -> None:
        for client in self.clients.values():
            await client.close()

    async def _approve(self, tool: str, path: str, command: str = "") -> bool:
        target = self.local.workspace.resolve(path)
        relative = target.relative_to(self.local.workspace.root).as_posix()
        decision = self.local.policy.decide(
            tool,
            relative,
            command,
            default="allow" if tool in {"load_skill", "read_file"} else "ask",
        )
        if decision == "deny":
            return False
        if decision == "allow":
            return True
        return await self.local.io.approve(
            ApprovalRequest(tool, f"{tool} in {relative}\n{command}")
        )

    async def execute(self, call: ToolCall) -> ToolResult:
        before = await self._hooks("before_tool", call)
        if before.is_error:
            return before
        result = await self._execute(call)
        if before.workspace_may_have_changed:
            result = replace(result, workspace_may_have_changed=True)
        after = await self._hooks("after_tool", call, result)
        if after.workspace_may_have_changed:
            result = replace(
                result, workspace_may_have_changed=True, verification_command=None
            )
        if after.is_error:
            result = replace(
                result,
                content=result.content + "\nAfter hook failed\n" + after.content,
                is_error=True,
                workspace_may_have_changed=True,
                verification_command=None,
            )
        return result

    async def _execute(self, call: ToolCall) -> ToolResult:
        try:
            if call.name == "load_skill":
                arguments = _SkillInput.model_validate_json(call.arguments_json)
                relative = self.context.skills().get(arguments.name)
                if relative is None:
                    return ToolResult("Unknown project skill.", is_error=True)
                if not await self._approve(
                    "load_skill", relative
                ) or not await self._approve("read_file", relative):
                    return ToolResult("Skill access declined.", is_error=True)
                return ToolResult(
                    self.context.load_skill(arguments.name, arguments.arguments)
                )
            if call.name == "delegate_task":
                task = _DelegateInput.model_validate_json(call.arguments_json).task
                if not await self._approve("delegate_task", "."):
                    return ToolResult("Delegation declined.", is_error=True)
                return await self._delegate(task)
            for client in self.clients.values():
                if call.name in client._tools:
                    arguments = json.loads(call.arguments_json)
                    if not isinstance(arguments, dict):
                        raise ValueError("Expected tool arguments object.")
                    if not await self._approve(
                        call.name, client.server.cwd, call.arguments_json
                    ):
                        return ToolResult("MCP tool approval declined.", is_error=True)
                    return await client.call(call.name, arguments)
            return await self.local.execute(call)
        except (ValidationError, ValueError, OSError) as exc:
            return ToolResult(
                f"Extension input error ({type(exc).__name__}).", is_error=True
            )

    async def _hooks(
        self, event: str, call: ToolCall, result: ToolResult | None = None
    ) -> ToolResult:
        changed = False
        for hook in self.settings.hooks:
            if hook.event != event or not fnmatchcase(call.name, hook.tool):
                continue
            try:
                if not await self._approve("run_command", hook.cwd, hook.command):
                    return ToolResult(
                        "Hook command approval declined.",
                        is_error=True,
                        workspace_may_have_changed=changed,
                    )
                payload = json.dumps(
                    {
                        "event": event,
                        "tool_name": call.name,
                        "tool_input": json.loads(call.arguments_json),
                        "tool_result": result.content if result else None,
                    },
                    ensure_ascii=False,
                )
            except (ValueError, OSError, EOFError):
                return ToolResult(
                    "Invalid hook input or working directory.",
                    is_error=True,
                    workspace_may_have_changed=changed,
                )
            outcome = await run_command(
                self.local.workspace,
                RunCommandInput(
                    command=hook.command,
                    cwd=hook.cwd,
                    purpose="inspect",
                    timeout_seconds=hook.timeout_seconds,
                ),
                stdin_text=payload,
            )
            changed |= outcome.workspace_may_have_changed
            if outcome.is_error:
                return replace(outcome, workspace_may_have_changed=changed)
        return ToolResult("Hooks completed.", workspace_may_have_changed=changed)

    async def _delegate(self, task: str) -> ToolResult:
        child_io = _ChildIO(self.local.io)
        local = LocalTools(
            self.local.workspace,
            self.local.policy,
            child_io,
            allow_edit=False,
            project_context=self.context,
        )
        definitions = [
            entry
            for entry in tool_definitions(include_edit=False)
            if entry["function"]["name"] != "run_command"
        ]
        names = {entry["function"]["name"] for entry in definitions}

        async def execute(call: ToolCall) -> ToolResult:
            if call.name not in names:
                return ToolResult(
                    "This tool is disabled in a read-only subagent.", is_error=True
                )
            return await local.execute(call)

        child = CodingAgent(
            self.model,
            child_io,
            definitions,
            execute,
            max_steps=8,
            context_budget_chars=self.settings.context_budget_chars,
        )
        try:
            async with asyncio.timeout(180):
                result = await child.run(
                    task,
                    development_prompt()
                    + "\nYou are a read-only investigator.\n"
                    + self.context.instructions_for("."),
                    workspace_summary=self.local.workspace.summary(),
                )
            return ToolResult(result.text, is_error=result.status != "verified")
        except (TimeoutError, RuntimeError):
            return ToolResult("Subagent failed or timed out.", is_error=True)
