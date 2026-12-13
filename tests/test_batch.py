import asyncio
import io
import json

import pytest
from fakes import FakeModel, assistant_turn

from coding_agent import cli
from coding_agent.agent import ToolCall
from coding_agent.sessions import SessionStore
from coding_agent.workspace import Workspace

pytestmark = pytest.mark.asyncio


@pytest.fixture
def model(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "private-test-key")
    monkeypatch.setenv("CODING_AGENT_PROVIDER", "deepseek")
    monkeypatch.setattr("builtins.input", lambda _: pytest.fail("unexpected prompt"))
    fake = FakeModel([])
    monkeypatch.setattr(cli, "DeepSeekClient", lambda **kwargs: fake)
    return fake


def call(name, **args):
    return assistant_turn(
        "intermediate chatter", (ToolCall("id", name, json.dumps(args)),)
    )


async def test_text_read_only_still_displays_answer_but_blocks_writes(
    model, tmp_path, capsys
):
    model.turns.extend(
        [
            call("edit_file", path="created", old_text="", new_text="changed"),
            assistant_turn("Plan only."),
        ]
    )
    assert await cli.async_main(["run", "Plan", "--read-only"]) == 0
    output = capsys.readouterr().out
    assert "disabled" in output and "Plan only." in output
    assert not (tmp_path / "created").exists()


async def test_json_reads_multiline_task_and_returns_only_final_answer(
    model, tmp_path, monkeypatch, capsys
):
    (tmp_path / "app.py").write_text("private_source = 1")
    model.turns.extend([call("read_file", path="app.py"), assistant_turn("结果\nOK")])
    monkeypatch.setattr(
        "sys.stdin", io.TextIOWrapper(io.BytesIO("检查\napp.py\n".encode("utf-8-sig")))
    )

    assert await cli.async_main(["run", "-", "--output-format", "json"]) == 0

    output = capsys.readouterr().out
    result = json.loads(output)
    assert result["event"] == "result"
    assert result["exit_code"] == 0
    assert result["status"] == "completed"
    assert result["verification"] == "not_run"
    assert result["text"] == "结果\nOK"
    assert result["metrics"]["model_calls"] == 2
    assert result["metrics"]["tool_calls"] == 1
    assert model.messages[0][-1]["content"] == "检查\napp.py"
    assert result["session_id"] == SessionStore(Workspace(tmp_path)).latest()
    assert "private_source" not in output and "private-test-key" not in output


@pytest.mark.parametrize(
    "data", [b"\xff", b"", b"a" * 1_000_001], ids=["invalid", "empty", "too_large"]
)
async def test_invalid_stdin_is_a_usage_error(
    model, tmp_path, monkeypatch, capsys, data
):
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(data)))
    code = await cli.async_main(["run", "-", "--output-format", "json"])
    assert code == 2
    assert json.loads(capsys.readouterr().out)["exit_code"] == code
    assert not (tmp_path / ".coding-agent").exists()


async def test_unavailable_git_scope_reports_failure_before_calling_model(
    model, capsys
):
    code = await cli.async_main(["review", "--staged", "--output-format", "json"])
    result = json.loads(capsys.readouterr().out)
    assert result["exit_code"] == code == 1
    assert result["error_type"] == "ReviewScopeError"
    assert result["metrics"]["model_calls"] == 0


@pytest.mark.parametrize("command", [["run", "Inspect"], ["review"]])
async def test_batch_ignores_project_grants_for_mutations_and_declines_ask(
    model, tmp_path, capsys, command
):
    settings = tmp_path / ".coding-agent"
    settings.mkdir()
    (settings / "settings.toml").write_text(
        '[[permissions]]\ntool = "*"\naction = "allow"\n'
    )
    (tmp_path / ".env").write_text("secret evidence")
    model.turns.extend(
        [
            call("edit_file", path="created", old_text="", new_text="changed"),
            call("run_command", command="echo changed > launched", purpose="inspect"),
            call("read_file", path=".env"),
            assistant_turn("Limited inspection."),
        ]
    )

    assert await cli.async_main([*command, "--output-format", "jsonl"]) == 0

    output = capsys.readouterr().out
    records = [json.loads(line) for line in output.splitlines()]
    assert records[0]["event"] == "turn_started"
    assert [r["tool"] for r in records if r["event"] == "tool_started"] == [
        "unknown",
        "unknown",
        "read_file",
    ]
    assert records[-1]["event"] == "result"
    assert records[-1]["metrics"]["tool_errors"] == 3
    assert records[-1]["read_only"]
    assert "intermediate chatter" not in output and "launched" not in output
    assert "secret evidence" not in str(model.messages)
    assert not (tmp_path / "created").exists() and not (tmp_path / "launched").exists()
    if command == ["review"]:
        assert records[-1]["session_id"] is None
        assert not (settings / "state").exists()


async def test_jsonl_budget_failure_preserves_edits_and_sanitizes_trace(
    model, tmp_path, capsys
):
    model.turns.append(call("edit_file", path="a.txt", old_text="", new_text="private"))
    code = await cli.async_main(
        [
            "run",
            "create",
            "--auto",
            "--max-model-calls",
            "1",
            "--output-format",
            "jsonl",
        ]
    )
    output = capsys.readouterr().out
    records = [json.loads(line) for line in output.splitlines()]
    assert "private" not in output
    assert (tmp_path / "a.txt").exists()
    assert records[-2]["event"] == "turn_failed"
    assert records[-1]["event"] == "result"
    assert records[-1]["exit_code"] == code == 1
    assert records[-1]["status"] == "failed"
    assert records[-1]["error_type"] == "ModelBudgetExceeded"
    assert records[-1]["changed_files"] == ["a.txt"]
    assert records[-1]["verification"] == "pending"


async def test_cancelled_review_emits_one_final_result(model, monkeypatch, capsys):
    async def cancel(*args, **kwargs):
        raise asyncio.CancelledError

    monkeypatch.setattr(model, "complete", cancel)
    assert await cli.async_main(["review", "--output-format", "json"]) == 130
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "cancelled"
    assert result["exit_code"] == 130
    assert result["metrics"]["failed_model_calls"] == 1


@pytest.mark.parametrize(
    "args",
    [
        [],
        [" "],
        ["task", "--max-model-calls", "0"],
        ["task", "--check", "echo unsafe"],
        ["task", "--auto", "--check", " "],
    ],
)
async def test_invalid_batch_requests_never_prompt_or_start_a_session(
    model, tmp_path, capsys, args
):
    assert await cli.async_main(["run", *args, "--output-format", "json"]) == 2
    result = json.loads(capsys.readouterr().out)
    assert result["exit_code"] == 2
    assert not (tmp_path / ".coding-agent").exists()


async def test_final_checks_override_model_success_and_stop_on_first_failure(
    model, tmp_path, capsys
):
    model.turns.extend(
        [
            call("run_command", command="echo prior success", purpose="verify"),
            assistant_turn("Everything passed."),
        ]
    )
    code = await cli.async_main(
        [
            "run",
            "Check",
            "--auto",
            "--output-format",
            "jsonl",
            "--check",
            "echo secret-output",
            "--check",
            "exit /b 1",
            "--check",
            "echo wrong > continued",
        ]
    )

    output = capsys.readouterr().out
    events = [json.loads(line) for line in output.splitlines()]
    result = events[-1]
    assert [(e["event"], e["check"]) for e in events if "check" in e] == [
        ("check_started", 1),
        ("check_completed", 1),
        ("check_started", 2),
        ("check_completed", 2),
    ]
    assert [e["is_error"] for e in events if e["event"] == "check_completed"] == [
        False,
        True,
    ]
    assert code == result["exit_code"] == 1
    assert result["status"] == "unverified"
    assert result["checks"] == {"passed": 1, "requested": 3}
    assert "Everything passed." not in output and "secret-output" not in output
    assert not (tmp_path / "continued").exists()
    state, _ = SessionStore(Workspace(tmp_path)).load(result["session_id"])
    assert state.workspace_dirty and state.verification_command is None


async def test_required_checks_verify_latest_edit_without_extra_model_calls(
    model, tmp_path, capsys
):
    model.turns.extend(
        [
            call("edit_file", path="added.txt", old_text="", new_text="value"),
            assistant_turn("Added."),
        ]
    )
    code = await cli.async_main(
        [
            "run",
            "Create",
            "--auto",
            "--output-format",
            "json",
            "--check",
            "type added.txt",
            "--check",
            "echo ok",
        ]
    )
    result = json.loads(capsys.readouterr().out)
    assert code == 0
    assert result["verification"] == "passed"
    assert result["checks"] == {"passed": 2, "requested": 2}
    assert result["metrics"]["model_calls"] == 2
    assert result["text"] == "Added."
    assert result["changed_files"] == ["added.txt"]
    state, _ = SessionStore(Workspace(tmp_path)).load(result["session_id"])
    assert not state.workspace_dirty and state.verification_command == "echo ok"


@pytest.mark.parametrize("action", ["deny", "ask"])
async def test_batch_checks_respect_explicit_permissions(
    model, tmp_path, capsys, action
):
    settings = tmp_path / ".coding-agent"
    settings.mkdir()
    (settings / "settings.toml").write_text(
        f'[[permissions]]\ntool = "run_command"\naction = "{action}"\n'
    )
    model.turns.append(assistant_turn("Done"))
    assert (
        await cli.async_main(
            [
                "run",
                "Check",
                "--auto",
                "--output-format",
                "json",
                "--check",
                "echo wrong > launched",
            ]
        )
        == 1
    )
    assert not (tmp_path / "launched").exists()
    assert json.loads(capsys.readouterr().out)["status"] == "unverified"
