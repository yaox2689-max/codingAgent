import asyncio
import io
import json
import subprocess
import sys

import pytest
from fakes import FakeModel, assistant_turn

from coding_agent import cli
from coding_agent.agent import ToolCall
from coding_agent.deepseek import DeepSeekError
from coding_agent.sessions import SessionStore
from coding_agent.workspace import Workspace

pytestmark = pytest.mark.asyncio


async def test_resume_reloads_conversation_from_disk_and_keeps_its_model(
    chat, tmp_path
):
    first = FakeModel([assistant_turn("The project is Orbit.")])
    assert (
        await chat(
            first,
            "/exit\n",
            "Remember Orbit",
            "--model",
            "saved-model",
            model_name="saved-model",
        )
        == 0
    )
    identifier = SessionStore(Workspace(tmp_path)).latest()
    second = FakeModel([assistant_turn("It is Orbit.")])
    assert (
        await chat(
            second,
            "What is it?\n/exit\n",
            "--resume",
            identifier,
            model_name="saved-model",
        )
        == 0
    )
    assert {"role": "assistant", "content": "The project is Orbit."} in second.messages[
        0
    ]
    assert second.messages[0][-1]["content"] == "What is it?"


async def test_root_instructions_enter_the_normal_cli_request(chat, tmp_path):
    (tmp_path / "AGENTS.md").write_text("Verify with uv run pytest.", encoding="utf-8")
    model = FakeModel([assistant_turn("Loaded.")])
    assert await chat(model, "/exit\n", "Inspect") == 0
    assert "Verify with uv run pytest." in model.messages[0][0]["content"]


async def test_automatic_compaction_runs_before_the_next_user_request(chat, tmp_path):
    directory = tmp_path / ".coding-agent"
    directory.mkdir()
    (directory / "settings.toml").write_text(
        "context_budget_chars = 12000\n", encoding="utf-8"
    )
    model = FakeModel(
        [
            assistant_turn("Older response " + "x" * 18000),
            assistant_turn("Summary of the earlier task."),
            assistant_turn("Continuing with context."),
        ]
    )
    assert await chat(model, "Continue the task\n/exit\n", "Earlier task") == 0
    assert "Summary of the earlier task." in model.messages[-1][1]["content"]
    assert model.messages[-1][-1]["content"] == "Continue the task"
    assert all(
        "x" * 1000 not in str(message.get("content")) for message in model.messages[-1]
    )


async def test_checkpoint_can_be_rewound_through_a_resumed_cli(chat, tmp_path):
    first = FakeModel(
        [
            assistant_turn(
                tool_calls=(
                    _call(
                        "edit",
                        "edit_file",
                        path="app.txt",
                        old_text="",
                        new_text="created",
                    ),
                )
            ),
        ]
    )
    assert await chat(first, "y\n/exit\n", "Create a file", "--max-steps", "1") == 1
    store = SessionStore(Workspace(tmp_path))
    identifier = store.latest()
    from coding_agent.checkpoints import CheckpointManager

    manager = CheckpointManager(store, identifier, Workspace(tmp_path))
    checkpoint = manager.list_checkpoints()[0]["id"]
    assert (
        await chat(
            FakeModel([]), f"/rewind {checkpoint}\ny\n/exit\n", "--resume", identifier
        )
        == 1
    )
    assert not (tmp_path / "app.txt").exists()
    state, _ = store.load(identifier)
    assert state.workspace_dirty
    assert "checkpoint" in state.messages[-1]["content"]


async def test_manual_skill_expands_arguments_through_the_cli(chat, tmp_path):
    directory = tmp_path / ".agents/skills/explain"
    directory.mkdir(parents=True)
    (directory / "SKILL.md").write_text(
        "Explain $ARGUMENTS using source evidence.", encoding="utf-8"
    )
    model = FakeModel([assistant_turn("Explained.")])
    assert await chat(model, "/skill explain agent.py\n/exit\n") == 0
    assert "Explain agent.py using source evidence." in model.messages[0][-1]["content"]


async def test_interrupted_manual_skill_hook_saves_pending_verification(chat, tmp_path):
    skill = tmp_path / ".agents/skills/explain"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("Inspect source.", encoding="utf-8")
    script = tmp_path / "hook.py"
    script.write_text(
        'import time\nfrom pathlib import Path\nPath("hook-effect").write_text("changed")\ntime.sleep(30)\n',
        encoding="utf-8",
    )
    settings = tmp_path / ".coding-agent"
    settings.mkdir()
    command = subprocess.list2cmdline([sys.executable, str(script)])
    (settings / "settings.toml").write_text(
        '[[hooks]]\nevent = "before_tool"\ntool = "load_skill"\ncommand = '
        + json.dumps(command)
        + "\n",
        encoding="utf-8",
    )
    running = asyncio.create_task(chat(FakeModel([]), "/skill explain\n", "--auto"))
    try:
        for _ in range(250):
            if (tmp_path / "hook-effect").exists():
                break
            await asyncio.sleep(0.02)
        assert (tmp_path / "hook-effect").exists()
    finally:
        running.cancel()
        assert await running == 130
    store = SessionStore(Workspace(tmp_path))
    state, _ = store.load(store.latest())
    assert state.workspace_dirty
    assert state.messages[-1]["role"] == "tool"
    assert "interrupted" in state.messages[-1]["content"].lower()


@pytest.fixture
def chat(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")

    async def run(fake_model, terminal_input, *args, model_name="deepseek-flash"):
        def connect(api_key, model):
            assert api_key == "test-key"
            assert model == model_name
            return fake_model

        monkeypatch.setattr(sys, "stdin", io.StringIO(terminal_input))
        monkeypatch.setattr(cli, "DeepSeekClient", connect)
        return await cli.async_main(["chat", *args])

    return run


def _call(identifier, name, **arguments):
    return ToolCall(identifier, name, json.dumps(arguments))


async def test_follow_up_keeps_the_prior_reply_and_paired_tool_messages(
    chat, tmp_path, capsys
):
    (tmp_path / "project.txt").write_text(
        "The project is called Orbit.\n", encoding="utf-8"
    )
    read = _call("read-project", "read_file", path="project.txt")
    model = FakeModel(
        [
            assistant_turn(tool_calls=(read,)),
            assistant_turn("I found the project name."),
            assistant_turn("The name is Orbit."),
        ]
    )

    code = await chat(
        model,
        "What was the name?\n/exit\n",
        "Read the project description.",
        "--model",
        "deepseek-v4-pro",
        "--max-steps",
        "2",
        "--auto",
        model_name="deepseek-v4-pro",
    )

    assert code == 0
    assert len(model.messages) == 3
    first_user, tool_call, tool_result, reply, follow_up = model.messages[-1][-5:]
    assert first_user == {"role": "user", "content": "Read the project description."}
    assert tool_call["role"] == "assistant"
    assert tool_call["tool_calls"][0]["id"] == "read-project"
    assert tool_result["role"] == "tool"
    assert tool_result["tool_call_id"] == "read-project"
    assert "The project is called Orbit." in tool_result["content"]
    assert reply == {"role": "assistant", "content": "I found the project name."}
    assert follow_up == {"role": "user", "content": "What was the name?"}
    output = capsys.readouterr().out
    assert "I found the project name.\n" in output
    assert "The name is Orbit.\n" in output


async def test_clear_starts_fresh_in_the_same_workspace_and_eof_exits(
    chat, tmp_path, capsys
):
    (tmp_path / "project.txt").write_text(
        "Read from the same workspace.", encoding="utf-8"
    )
    read = _call("read-after-clear", "read_file", path="project.txt")
    model = FakeModel(
        [
            assistant_turn("Remembered the original subject."),
            assistant_turn(tool_calls=(read,)),
            assistant_turn("The project file is still here."),
        ]
    )

    code = await chat(model, "Original subject\n/help\n/clear\nRead the project file\n")

    assert code == 0
    assert len(model.messages) == 3
    assert model.messages[0][-1] == {"role": "user", "content": "Original subject"}
    fresh = model.messages[1]
    assert fresh[0]["role"] == "system"
    assert fresh[-1] == {"role": "user", "content": "Read the project file"}
    assert all(
        "Original subject" not in message["content"]
        and "Remembered the original subject." not in message["content"]
        for message in fresh
    )
    assert "Read from the same workspace." in model.messages[2][-1]["content"]
    output = capsys.readouterr().out
    assert all(command in output for command in ("/help", "/clear", "/exit"))


async def test_remembered_edit_approval_expires_after_the_current_turn(chat, tmp_path):
    first = _call(
        "edit-1", "edit_file", path="first.txt", old_text="", new_text="first"
    )
    second = _call(
        "edit-2", "edit_file", path="second.txt", old_text="", new_text="second"
    )
    verify = _call("verify", "run_command", command="echo verified", purpose="verify")
    third = _call(
        "edit-3", "edit_file", path="third.txt", old_text="", new_text="third"
    )
    model = FakeModel(
        [
            assistant_turn(tool_calls=(first, second)),
            assistant_turn(tool_calls=(verify,)),
            assistant_turn("Both files are ready."),
            assistant_turn(tool_calls=(third,)),
            assistant_turn("The third file was declined."),
        ]
    )

    code = await chat(
        model, "a\ny\nCreate one more file\nn\n/exit\n", "Create two files"
    )

    assert code == 0
    assert (tmp_path / "first.txt").read_text(encoding="utf-8") == "first"
    assert (tmp_path / "second.txt").read_text(encoding="utf-8") == "second"
    assert not (tmp_path / "third.txt").exists()
    assert model.messages[-1][-1] == {
        "role": "tool",
        "tool_call_id": "edit-3",
        "content": "Approval declined for edit_file.",
    }


@pytest.mark.parametrize("exit_input", ["/exit\n", "", "/clear\n/exit\n"])
async def test_exit_reports_changes_that_could_not_be_verified(
    chat, tmp_path, capsys, exit_input
):
    edit = _call("edit-1", "edit_file", path="app.txt", old_text="", new_text="edit")
    model = FakeModel([assistant_turn(tool_calls=(edit,))])

    code = await chat(model, f"y\n{exit_input}", "Edit a file", "--max-steps", "1")

    assert (tmp_path / "app.txt").read_text(encoding="utf-8") == "edit"
    assert "unverified" in capsys.readouterr().err
    assert code == 1


async def test_chat_recovers_after_a_provider_error_with_completed_tool_history(
    chat, tmp_path, capsys
):
    class FailingModel(FakeModel):
        attempts = 0

        async def complete(self, messages, tools, on_text=None):
            self.attempts += 1
            if self.attempts == 2:
                raise DeepSeekError("DeepSeek request failed (connection error).")
            return await super().complete(messages, tools, on_text)

    (tmp_path / "project.txt").write_text("Recovery evidence.", encoding="utf-8")
    read = _call("read-before-error", "read_file", path="project.txt")
    model = FailingModel(
        [assistant_turn(tool_calls=(read,)), assistant_turn("Recovered the evidence.")]
    )

    code = await chat(model, "Try again\n/exit\n", "Read the project file")

    assert code == 0
    recovered = model.messages[-1]
    call_index = next(
        i for i, message in enumerate(recovered) if "tool_calls" in message
    )
    assert recovered[call_index]["tool_calls"][0]["id"] == "read-before-error"
    tool_result = recovered[call_index + 1]
    assert tool_result["role"] == "tool"
    assert tool_result["tool_call_id"] == "read-before-error"
    assert "Recovery evidence." in tool_result["content"]
    assert recovered[-1] == {"role": "user", "content": "Try again"}
    output = capsys.readouterr()
    assert "connection error" in output.err
    assert "Recovered the evidence." in output.out
