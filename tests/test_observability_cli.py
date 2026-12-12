import builtins
import json
from dataclasses import replace

import pytest
from fakes import FakeModel, assistant_turn

from coding_agent import cli
from coding_agent.agent import ToolCall
from coding_agent.sessions import SessionStore
from coding_agent.telemetry import TokenUsage
from coding_agent.workspace import Workspace

pytestmark = pytest.mark.asyncio


def install_model(monkeypatch, tmp_path, model):
    options = []

    def client(**kwargs):
        options.append(kwargs)
        return model

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "private-test-key")
    monkeypatch.setattr(cli, "DeepSeekClient", client)
    return options


async def test_budget_exhaustion_saves_metrics_and_safe_trace(
    monkeypatch, tmp_path, capsys
):
    (tmp_path / "app.py").write_text("value = 1\n")
    call = ToolCall("read", "read_file", '{"path":"app.py"}')
    model = FakeModel([assistant_turn(tool_calls=(call,)), assistant_turn("unused")])
    install_model(monkeypatch, tmp_path, model)

    assert await cli.async_main(["run", "Read app.py", "--max-model-calls", "1"]) == 1

    store = SessionStore(Workspace(tmp_path))
    state, _ = store.load(store.latest())
    assert state.metrics.model_calls == 1
    assert state.metrics.tool_calls == 1
    assert len(model.messages) == 1
    assert "budget exhausted" in capsys.readouterr().err
    assert await cli.async_main(["trace"]) == 0
    trace = json.loads(capsys.readouterr().out)
    assert trace["events"][-1]["event"] == "turn_failed"
    assert "private-test-key" not in json.dumps(trace)
    assert "Read app.py" not in json.dumps(trace)


async def test_stats_survives_clear_and_output_cap_reaches_provider(
    monkeypatch, tmp_path, capsys
):
    turn = replace(assistant_turn("Done"), usage=TokenUsage(24, 8, 4))
    options = install_model(monkeypatch, tmp_path, FakeModel([turn]))
    inputs = iter(["/clear", "/stats", "/exit"])
    monkeypatch.setattr(builtins, "input", lambda _: next(inputs))

    assert await cli.async_main(["chat", "Inspect", "--max-output-tokens", "512"]) == 0

    assert options[0]["max_output_tokens"] == 512
    output = capsys.readouterr().out
    assert "Model calls: 1" in output
    assert "input=24" in output and "output=8" in output and "cached=4" in output
    store = SessionStore(Workspace(tmp_path))
    state, _ = store.load(store.latest())
    assert state.metrics.model_calls == 1


async def test_delegation_consumes_the_parent_cli_budget(monkeypatch, tmp_path):
    call = ToolCall("delegate", "delegate_task", '{"task":"Inspect the source"}')
    model = FakeModel(
        [
            assistant_turn(tool_calls=(call,)),
            assistant_turn("Child result"),
            assistant_turn("unused"),
        ]
    )
    install_model(monkeypatch, tmp_path, model)

    assert (
        await cli.async_main(["run", "Inspect", "--auto", "--max-model-calls", "2"])
        == 1
    )

    assert len(model.messages) == 2
    store = SessionStore(Workspace(tmp_path))
    state, _ = store.load(store.latest())
    assert state.metrics.model_calls == 2


async def test_evaluate_defaults_to_offline_and_writes_report(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)

    def unexpected_client(*args, **kwargs):
        raise AssertionError("Offline evaluation must not create a provider client")

    monkeypatch.setattr(cli, "DeepSeekClient", unexpected_client)
    report = tmp_path / "reports" / "baseline.json"
    assert (
        await cli.async_main(["evaluate", "--case", "repair", "--report", str(report)])
        == 0
    )
    data = json.loads(report.read_text(encoding="utf-8"))
    assert data["mode"] == "offline_baseline"
    assert data["summary"] == {"passed": 1, "total": 1, "success_rate": 1.0}
    assert data["cases"][0]["reference_passed"]
    assert not (tmp_path / "calc.py").exists()


@pytest.mark.parametrize("command", ["run", "chat", "review"])
async def test_invalid_call_budget_is_rejected_before_credentials(
    monkeypatch, capsys, command
):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    assert await cli.async_main([command, "--max-model-calls", "0"]) == 2
    assert "positive" in capsys.readouterr().err
