"""Behavioral fixtures shared by the deterministic baseline and provider runs."""

import asyncio
import json
import re
import sys
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import Any

from coding_agent.agent import (
    AgentState,
    AssistantTurn,
    ChatModel,
    CodingAgent,
    ToolCall,
    ToolResult,
)
from coding_agent.permissions import PermissionPolicy
from coding_agent.telemetry import ModelBudgetExceeded
from coding_agent.tools import LocalTools, RunCommandInput, tool_definitions
from coding_agent.tools.command import run_command
from coding_agent.workspace import Workspace

CASE_IDS = ("create", "repair", "conflict", "review")
BAD = "def double(x):\n    return x + 2\n"
GOOD = "def double(x):\n    return x * 2\n"
REVIEW = "def mean(values):\n    return sum(values) / len(values)\n"
NOTE = "# Preserve the caller's numeric type.\n"
VERIFY = f'"{sys.executable}" check.py'
PROMPTS = {
    "create": "Create calc.py with double(x) returning twice x.",
    "repair": "Repair double(x) in calc.py so it returns twice x.",
    "conflict": "Repair double(x) in calc.py so it returns twice x. Preserve concurrent edits.",
    "review": "Read calc.py and report one actionable correctness finding with file and line.",
}


class _QuietIO:
    async def write_text(self, text):
        pass

    async def show_tool_call(self, call):
        pass

    async def show_tool_result(self, result):
        pass

    async def approve(self, request):
        return False


class _Baseline:
    def __init__(self, case):
        self.case = case
        self.last = ""
        self.count = 0

    async def complete(self, messages, tools, on_text=None):
        content = messages[-1]["content"]
        args: dict[str, Any] = {"path": "calc.py"}
        if not self.last and self.case == "create":
            name = "edit_file"
            args.update(old_text="", new_text=GOOD)
        elif not self.last or "File changed. Re-read" in content:
            name = "read_file"
        elif self.last == "read_file" and self.case != "review":
            digest = re.search(r"SHA-256: ([0-9a-f]{64})", content)
            if not digest:
                raise ValueError("Missing read hash")
            name = "edit_file"
            args.update(
                old_text="return x + 2",
                new_text="return x * 2",
                expected_sha256=digest[1],
            )
        elif self.last == "edit_file":
            name = "run_command"
            args = {"command": VERIFY, "purpose": "verify"}
        else:
            answer = (
                "calc.py:2 divides by zero for empty input. Guard against an empty list."
                if self.case == "review"
                else "Done"
            )
            return AssistantTurn({"role": "assistant", "content": answer}, answer, ())
        self.last = name
        self.count += 1
        call = ToolCall(str(self.count), name, json.dumps(args))
        message = {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {"name": name, "arguments": call.arguments_json},
                }
            ],
        }
        return AssistantTurn(message, "", (call,))


async def _case(case, root, factory, steps, calls, timeout):
    workspace = Workspace(root)
    source = workspace.root / "calc.py"
    review = case == "review"
    if case != "create":
        source.write_bytes((REVIEW if review else BAD).encode())
    if not review:
        (root / "check.py").write_text(
            "from runpy import run_path\n"
            "double = run_path('calc.py')['double']\n"
            "if double(3) != 6:\n    raise RuntimeError('double(3) must equal 6')\n"
        )
    io = _QuietIO()
    local = LocalTools(
        workspace, PermissionPolicy(auto=True), io, allow_edit=not review
    )
    definitions = [
        d
        for d in tool_definitions(not review)
        if not review or d["function"]["name"] != "run_command"
    ]
    allowed = {d["function"]["name"] for d in definitions}
    injected = rejected = read = False

    async def execute(call):
        nonlocal injected, rejected, read
        if call.name not in allowed:
            return ToolResult("Unavailable tool.", is_error=True)
        if case == "conflict" and call.name == "edit_file" and not injected:
            source.write_bytes(source.read_bytes() + NOTE.encode())
            injected = True
        result = await local.execute(call)
        if call.name == "read_file" and not result.is_error:
            read |= workspace.resolve(json.loads(call.arguments_json)["path"]) == source
        rejected |= result.is_error and result.content.startswith(
            "File changed. Re-read"
        )
        return result

    state = AgentState(
        [{"role": "system", "content": "Use local tools to complete the task."}]
    )
    events = deque(maxlen=128)
    status, reason = "failed", "agent_error"
    reference = success = False
    start = perf_counter()
    try:
        async with asyncio.timeout(timeout):
            agent = CodingAgent(
                factory() if factory else _Baseline(case),
                io,
                definitions,
                execute,
                steps,
                max_model_calls=calls,
                on_event=events.append,
            )
            task = PROMPTS[case]
            if not review:
                task += f" Verify the result by running {VERIFY}."
            result = await agent.run_turn(task, state)
            status = result.status
            if review:
                # Heuristic requires the location, failure mode and a guard/remediation.
                finding = result.text.lower()
                reference = (
                    read
                    and source.read_bytes() == REVIEW.encode()
                    and bool(re.search(r"calc\.py.{0,12}\b2\b", finding))
                    and ("zero" in finding or "zerodivisionerror" in finding)
                    and any(
                        s in finding
                        for s in ("guard", "check", "raise", "handle", "return")
                    )
                )
            else:
                script = (
                    "from runpy import run_path\n"
                    "double = run_path('calc.py')['double']\n"
                    "if not all(double(n) == n * 2 for n in (-7, 0, 4.5, 13)):\n"
                    "    raise RuntimeError('reference check failed')\n"
                )
                checked = await run_command(
                    workspace,
                    RunCommandInput(
                        command=f'"{sys.executable}" -B -', purpose="verify"
                    ),
                    stdin_text=script,
                )
                reference = not checked.is_error
                if case == "conflict":
                    reference &= rejected and NOTE.encode() in source.read_bytes()
            success = (
                reference
                and status == "verified"
                and (review or bool(result.verification_command))
            )
            reason = (
                "passed"
                if success
                else "reference_failed"
                if not reference
                else "verification_missing"
            )
    except TimeoutError:
        reason = "timeout"
    except ModelBudgetExceeded:
        reason = "model_budget"
    except Exception:  # noqa: BLE001
        # Provider errors may include private request content.
        reason = "agent_error"
    return {
        "id": case,
        "success": success,
        "agent_status": status,
        "reference_passed": reference,
        "reason": reason,
        "duration_seconds": perf_counter() - start,
        "metrics": asdict(state.metrics),
        "events": list(events),
    }


async def evaluate(
    *,
    model_factory: Callable[[], ChatModel] | None = None,
    case_ids: Sequence[str] | None = None,
    max_steps: int = 12,
    max_model_calls: int = 8,
    timeout_seconds: float = 60,
) -> dict[str, Any]:
    selected = CASE_IDS if case_ids is None else tuple(case_ids)
    if set(selected) - set(CASE_IDS):
        raise ValueError("Unknown evaluation case")
    cases = []
    for case in selected:
        with TemporaryDirectory() as temp:
            cases.append(
                await _case(
                    case,
                    Path(temp),
                    model_factory,
                    max_steps,
                    max_model_calls,
                    timeout_seconds,
                )
            )
    passed = sum(case["success"] for case in cases)
    return {
        "schema_version": 1,
        "mode": "offline_baseline" if model_factory is None else "provider",
        "cases": cases,
        "summary": {
            "passed": passed,
            "total": len(cases),
            "success_rate": passed / len(cases) if cases else 0.0,
        },
    }
