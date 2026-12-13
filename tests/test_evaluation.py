import asyncio
import os
import py_compile
from pathlib import Path

from coding_agent.agent import AssistantTurn
from coding_agent.evaluation import evaluate


def test_baseline():
    report = asyncio.run(evaluate())
    assert report["summary"]["passed"] == 4
    conflict = next(c for c in report["cases"] if c["id"] == "conflict")
    assert conflict["metrics"]["tool_errors"] >= 1


class Done:
    async def complete(self, messages, tools, on_text=None):
        return AssistantTurn({"role": "assistant", "content": "Done"}, "Done", ())


def test_false_claim():
    report = asyncio.run(evaluate(model_factory=Done, case_ids=["repair"]))
    assert not report["cases"][0]["reference_passed"]
    assert not report["cases"][0]["success"]


def test_budget():
    report = asyncio.run(evaluate(case_ids=["repair"], max_model_calls=1))
    assert not report["cases"][0]["success"]


def test_timeout():
    class Slow(Done):
        async def complete(self, messages, tools, on_text=None):
            await asyncio.sleep(10)
            return await super().complete(messages, tools, on_text)

    report = asyncio.run(
        evaluate(model_factory=Slow, case_ids=["review"], timeout_seconds=0.02)
    )
    assert report["cases"][0]["reason"] == "timeout"


def test_reference_checks_current_source_despite_stale_bytecode(tmp_path):
    from coding_agent.evaluation import BAD, _Baseline, _case

    class ConcurrentEdit(_Baseline):
        async def complete(self, messages, tools, on_text=None):
            turn = await super().complete(messages, tools, on_text)
            if not turn.tool_calls:
                source = tmp_path / "calc.py"
                stamp = source.stat()
                py_compile.compile(str(source), doraise=True)
                source.write_bytes(BAD.encode())
                os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            return turn

    report = asyncio.run(
        _case("repair", tmp_path, lambda: ConcurrentEdit("repair"), 12, 8, 10)
    )
    assert report["agent_status"] == "verified"
    assert not report["reference_passed"]
    assert not report["success"]


def test_review_read_evidence_accepts_windows_relative_path():
    from fakes import assistant_turn

    from coding_agent.agent import ToolCall

    class WindowsReader(Done):
        def __init__(self):
            self.read = False

        async def complete(self, messages, tools, on_text=None):
            if not self.read:
                self.read = True
                return assistant_turn(
                    tool_calls=(
                        ToolCall("read", "read_file", '{"path":".\\\\calc.py"}'),
                    )
                )
            return assistant_turn(
                "calc.py:2 divides by zero for empty input. Guard against an empty list."
            )

    report = asyncio.run(evaluate(model_factory=WindowsReader, case_ids=["review"]))
    assert report["cases"][0]["success"]


def test_review_read_evidence_accepts_relative_workspace_root(tmp_path, monkeypatch):
    from coding_agent.evaluation import _case

    monkeypatch.chdir(tmp_path)
    report = asyncio.run(_case("review", Path("."), None, 12, 8, 10))

    assert report["reference_passed"], report["reason"]
    assert report["success"]


def test_reference_checks_are_not_disabled_by_python_optimize(monkeypatch):
    import json

    from fakes import FakeModel, assistant_turn

    from coding_agent.agent import ToolCall
    from coding_agent.evaluation import VERIFY

    monkeypatch.setenv("PYTHONOPTIMIZE", "1")
    model = FakeModel(
        [
            assistant_turn(
                tool_calls=(
                    ToolCall(
                        "verify",
                        "run_command",
                        json.dumps({"command": VERIFY, "purpose": "verify"}),
                    ),
                )
            ),
            assistant_turn("Done"),
            assistant_turn("Done"),
            assistant_turn("Done"),
        ]
    )
    report = asyncio.run(evaluate(model_factory=lambda: model, case_ids=["repair"]))
    assert not report["cases"][0]["reference_passed"]
    assert not report["cases"][0]["success"]
