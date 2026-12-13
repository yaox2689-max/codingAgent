"""Output contract for single-task CLI invocations."""

import json
from collections.abc import Callable
from dataclasses import asdict, dataclass, field

from coding_agent.agent import AgentResult, AgentState, ToolCall, ToolResult
from coding_agent.sessions import safe_event
from coding_agent.tools import LocalTools


@dataclass
class TaskReport:
    output_format: str
    read_only: bool
    checks: list[str]
    passed: int = 0
    session_id: str | None = None
    state: AgentState = field(default_factory=lambda: AgentState([]))
    result: AgentResult | None = None
    error_type: str | None = None

    @property
    def batch(self) -> bool:
        return self.output_format != "text"

    def on_event(self, event: dict) -> None:
        if self.output_format == "jsonl":
            print(json.dumps(safe_event(event)), flush=True)

    async def run_checks(
        self, local: LocalTools, record_event: Callable[[dict], None]
    ) -> ToolResult:
        # Use the local permission checks and command runner, independently of
        # model-selected tools and project hooks. Never feed output to the model.
        for index, command in enumerate(self.checks, start=1):
            call = ToolCall(
                f"check-{index}",
                "run_command",
                json.dumps({"command": command, "purpose": "verify"}),
            )
            record_event({"event": "check_started", "check": index})
            await local.io.show_tool_call(call)
            outcome = await local.execute(call)
            failed = outcome.is_error or not outcome.verification_command
            record_event(
                {"event": "check_completed", "check": index, "is_error": failed}
            )
            await local.io.show_tool_result(outcome)
            if failed:
                return ToolResult(
                    f"Required check {index} of {len(self.checks)} did not pass.",
                    is_error=True,
                )
            self.passed += 1
        return ToolResult(
            "Required checks passed.", verification_command=self.checks[-1]
        )

    def finish(self, code: int) -> None:
        if not self.batch:
            return
        status = "failed"
        if code == 0:
            status = "completed"
        elif code == 130:
            status = "cancelled"
        elif self.result and self.result.status == "unverified":
            status = "unverified"
        verification = "not_run"
        if self.state.workspace_dirty:
            verification = "pending"
        elif self.state.verification_command:
            verification = "passed"
        payload = {
            "event": "result",
            "exit_code": code,
            "status": status,
            "error_type": self.error_type,
            "text": self.result.text if self.result else "",
            "session_id": self.session_id,
            "read_only": self.read_only,
            "changed_files": sorted(self.state.changed_files),
            "verification": verification,
            "checks": {"requested": len(self.checks), "passed": self.passed},
            "metrics": asdict(self.state.metrics),
        }
        print(json.dumps(payload), flush=True)
