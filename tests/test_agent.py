import pytest
from fakes import FakeIO, FakeModel, ScriptedExecutor, assistant_turn

from coding_agent.agent import (
    AgentResult,
    AgentState,
    CodingAgent,
    ToolCall,
    ToolResult,
)

pytestmark = pytest.mark.asyncio


async def test_text_only_turn_finishes_verified_when_nothing_changed():
    model = FakeModel([assistant_turn("All done.")])
    io = FakeIO()
    agent = CodingAgent(model, io, [], ScriptedExecutor([]))

    result = await agent.run("Check the project.", "You are a coding assistant.")

    assert result == AgentResult("All done.", "verified", (), None)
    assert io.texts == ["All done."]
    assert model.messages == [
        [
            {"role": "system", "content": "You are a coding assistant."},
            {"role": "user", "content": "Check the project."},
        ]
    ]


async def test_final_check_failure_withholds_streamed_success_and_saves_dirty_state():
    class StreamingModel:
        async def complete(self, messages, tools, on_text=None):
            assert on_text is not None
            await on_text("All green.")
            return assistant_turn("All green.")

    saved = []

    async def check():
        assert saved[-1] == (True, None)
        return ToolResult("Check 1 failed.", is_error=True)

    io = FakeIO()
    agent = CodingAgent(
        StreamingModel(),
        io,
        [],
        ScriptedExecutor([]),
        final_check=check,
        on_state=lambda s: saved.append((s.workspace_dirty, s.verification_command)),
    )
    state = AgentState([], verification_command="previously successful")
    result = await agent.run_turn("Check this.", state)

    assert result.status == "unverified"
    assert saved[-1] == (True, None)
    assert io.texts == ["Check 1 failed."]
    assert "All green." not in str(state.messages)


async def test_follow_up_still_requires_verification_after_previous_turn_hit_step_limit():
    edit = ToolCall("edit-1", "edit_file", "{}")
    verify = ToolCall("verify-1", "run_command", "{}")
    model = FakeModel(
        [
            assistant_turn(tool_calls=(edit,)),
            assistant_turn("The edit is done."),
            assistant_turn("Still done."),
            assistant_turn("It was already verified."),
            assistant_turn(tool_calls=(verify,)),
            assistant_turn("Tests passed."),
        ]
    )
    io = FakeIO()
    agent = CodingAgent(
        model,
        io,
        [],
        ScriptedExecutor(
            [
                ToolResult("edited", changed_files=("app.py",)),
                ToolResult("1 passed", verification_command="pytest -q"),
            ]
        ),
        max_steps=3,
    )
    state = AgentState([{"role": "system", "content": "Verify edits."}])

    first = await agent.run_turn("Edit app.py.", state)
    second = await agent.run_turn("Verify the edit.", state)

    assert first.status == "failed"
    assert second == AgentResult("Tests passed.", "verified", ("app.py",), "pytest -q")
    assert io.texts == ["Tests passed."]
    assert "The edit is done." not in [
        message.get("content") for message in model.messages[3]
    ]


async def test_tool_result_follows_complete_assistant_message_with_matching_id():
    call = ToolCall("call-1", "lookup", '{"path":"README.md"}')
    turn = assistant_turn("I will check the README.", (call,))
    model = FakeModel([turn, assistant_turn("Found it.")])
    io = FakeIO()
    agent = CodingAgent(model, io, [], ScriptedExecutor([ToolResult("Found file")]))

    await agent.run("Find the README.", "Help with this project.")

    assert model.messages[1][2:] == [
        turn.message,
        {"role": "tool", "tool_call_id": "call-1", "content": "Found file"},
    ]
    assert io.tool_calls == [call]
    assert io.tool_results == [ToolResult("Found file")]


async def test_two_tool_calls_execute_in_response_order():
    first = ToolCall("call-1", "lookup", '{"path":"first.txt"}')
    second = ToolCall("call-2", "lookup", '{"path":"second.txt"}')
    model = FakeModel(
        [assistant_turn(tool_calls=(first, second)), assistant_turn("Found both.")]
    )
    executor = ScriptedExecutor([ToolResult("First file"), ToolResult("Second file")])
    agent = CodingAgent(model, FakeIO(), [], executor)

    await agent.run("Find two files.", "Help with this project.")

    assert executor.calls == [first, second]
    assert model.messages[1][-2:] == [
        {"role": "tool", "tool_call_id": "call-1", "content": "First file"},
        {"role": "tool", "tool_call_id": "call-2", "content": "Second file"},
    ]


async def test_executor_exception_is_reported_to_model_as_tool_failure():
    call = ToolCall("call-1", "lookup", "{}")
    model = FakeModel(
        [assistant_turn(tool_calls=(call,)), assistant_turn("The lookup failed.")]
    )
    io = FakeIO()
    executor = ScriptedExecutor([RuntimeError("Lookup unavailable")])
    agent = CodingAgent(model, io, [], executor)

    result = await agent.run("Find a file.", "Help with this project.")

    assert result.text == "The lookup failed."
    assert len(io.tool_results) == 1
    failure = io.tool_results[0]
    assert failure.is_error
    assert "Lookup unavailable" in failure.content
    assert model.messages[1][-1] == {
        "role": "tool",
        "tool_call_id": "call-1",
        "content": failure.content,
    }


async def test_malformed_arguments_return_executor_error_and_model_continues():
    malformed = ToolCall("call-1", "lookup", "{")
    corrected = ToolCall("call-2", "lookup", "{}")
    model = FakeModel(
        [
            assistant_turn(tool_calls=(malformed,)),
            assistant_turn(tool_calls=(corrected,)),
            assistant_turn("Found it on retry."),
        ]
    )
    executor = ScriptedExecutor(
        [ToolResult("Invalid arguments", is_error=True), ToolResult("Found file")]
    )
    agent = CodingAgent(model, FakeIO(), [], executor)

    result = await agent.run("Find a file.", "Help with this project.")

    assert executor.calls == [malformed, corrected]
    assert model.messages[1][-1] == {
        "role": "tool",
        "tool_call_id": "call-1",
        "content": "Invalid arguments",
    }
    assert result.text == "Found it on retry."


async def test_third_consecutive_identical_tool_call_returns_error_without_execution():
    first = ToolCall("call-1", "lookup", "{}")
    second = ToolCall("call-2", "lookup", "{}")
    third = ToolCall("call-3", "lookup", "{}")
    model = FakeModel(
        [
            assistant_turn(tool_calls=(first,)),
            assistant_turn(tool_calls=(second,)),
            assistant_turn(tool_calls=(third,)),
            assistant_turn("Stopped repeating the lookup."),
        ]
    )
    io = FakeIO()
    executor = ScriptedExecutor(
        [ToolResult("First lookup"), ToolResult("Second lookup")]
    )
    agent = CodingAgent(model, io, [], executor)

    await agent.run("Find a file.", "Help with this project.")

    assert executor.calls == [first, second]
    failure = io.tool_results[2]
    assert failure.is_error
    assert "repeated" in failure.content.lower()
    assert model.messages[3][-1] == {
        "role": "tool",
        "tool_call_id": "call-3",
        "content": failure.content,
    }


async def test_running_out_of_model_steps_returns_failed():
    call = ToolCall("call-1", "lookup", "{}")
    model = FakeModel(
        [assistant_turn(tool_calls=(call,)), assistant_turn("Found the file.")]
    )
    executor = ScriptedExecutor([ToolResult("Found file")])
    agent = CodingAgent(model, FakeIO(), [], executor, max_steps=1)

    result = await agent.run("Find a file.", "Help with this project.")

    assert result.status == "failed"
    assert len(model.messages) == 1
    assert executor.calls == [call]


async def test_edit_without_verification_gets_two_reminders_then_finishes_unverified():
    edit = ToolCall("edit-1", "edit_file", "{}")
    model = FakeModel(
        [
            assistant_turn(tool_calls=(edit,)),
            assistant_turn("Finished once."),
            assistant_turn("Finished twice."),
            assistant_turn("Cannot verify."),
        ]
    )
    agent = CodingAgent(
        model,
        FakeIO(),
        [],
        ScriptedExecutor([ToolResult("edited", changed_files=("app.py",))]),
    )

    result = await agent.run("Change the app.", "Be careful.")

    assert result.status == "unverified"
    assert result.changed_files == ("app.py",)
    assert "could not be verified" in result.text.lower()
    reminders = [
        message
        for message in model.messages[-1]
        if message.get("role") == "user"
        and "verification" in str(message.get("content", "")).lower()
    ]
    assert len(reminders) == 2


async def test_failed_verification_does_not_clear_dirty_state():
    edit = ToolCall("edit-1", "edit_file", "{}")
    verify = ToolCall("verify-1", "run_command", "{}")
    model = FakeModel(
        [
            assistant_turn(tool_calls=(edit,)),
            assistant_turn(tool_calls=(verify,)),
            assistant_turn("Tests failed."),
            assistant_turn("Still failed."),
            assistant_turn("Stopping."),
        ]
    )
    executor = ScriptedExecutor(
        [
            ToolResult("edited", changed_files=("app.py",)),
            ToolResult("1 failed", is_error=True),
        ]
    )
    agent = CodingAgent(model, FakeIO(), [], executor)

    result = await agent.run("Fix the app.", "Be careful.")

    assert result.status == "unverified"
    assert result.verification_command is None


async def test_successful_verification_after_latest_edit_finishes_verified():
    edit = ToolCall("edit-1", "edit_file", "{}")
    verify = ToolCall("verify-1", "run_command", "{}")
    model = FakeModel(
        [
            assistant_turn(tool_calls=(edit,)),
            assistant_turn(tool_calls=(verify,)),
            assistant_turn("All checks pass."),
        ]
    )
    executor = ScriptedExecutor(
        [
            ToolResult("edited", changed_files=("app.py",)),
            ToolResult("1 passed", verification_command="pytest -q"),
        ]
    )
    agent = CodingAgent(model, FakeIO(), [], executor)

    result = await agent.run("Fix the app.", "Be careful.")

    assert result == AgentResult(
        "All checks pass.", "verified", ("app.py",), "pytest -q"
    )


async def test_edit_after_successful_verification_makes_result_dirty_again():
    first_edit = ToolCall("edit-1", "edit_file", "{}")
    verify = ToolCall("verify-1", "run_command", "{}")
    second_edit = ToolCall("edit-2", "edit_file", '{"path":"other.py"}')
    model = FakeModel(
        [
            assistant_turn(tool_calls=(first_edit,)),
            assistant_turn(tool_calls=(verify,)),
            assistant_turn(tool_calls=(second_edit,)),
            assistant_turn("Done."),
            assistant_turn("Done again."),
            assistant_turn("Unverified final edit."),
        ]
    )
    executor = ScriptedExecutor(
        [
            ToolResult("edited", changed_files=("app.py",)),
            ToolResult("passed", verification_command="pytest -q"),
            ToolResult("edited", changed_files=("other.py",)),
        ]
    )
    agent = CodingAgent(model, FakeIO(), [], executor)

    result = await agent.run("Fix both files.", "Be careful.")

    assert result.status == "unverified"
    assert result.changed_files == ("app.py", "other.py")
    assert result.verification_command is None


async def test_workspace_summary_is_inserted_before_task_when_provided():
    model = FakeModel([assistant_turn("Ready.")])
    agent = CodingAgent(model, FakeIO(), [], ScriptedExecutor([]))

    await agent.run(
        "Change the app.",
        "Be careful.",
        workspace_summary="Workspace: C:/project",
    )

    assert model.messages[0] == [
        {"role": "system", "content": "Be careful."},
        {"role": "user", "content": "Workspace: C:/project"},
        {"role": "user", "content": "Change the app."},
    ]


async def test_streamed_assistant_text_is_not_printed_twice():
    class StreamingModel:
        async def complete(self, messages, tools, on_text=None):
            assert on_text is not None
            await on_text("Hel")
            await on_text("lo")
            return assistant_turn("Hello")

    io = FakeIO()
    agent = CodingAgent(StreamingModel(), io, [], ScriptedExecutor([]))

    result = await agent.run("Say hello.", "Be concise.")

    assert result.text == "Hello"
    assert io.texts == ["Hel", "lo"]


async def test_shell_only_change_requires_later_verification():
    command = ToolCall("command-1", "run_command", "{}")
    model = FakeModel(
        [
            assistant_turn(tool_calls=(command,)),
            assistant_turn("Generated the project."),
            assistant_turn("It is complete."),
            assistant_turn("Stopping now."),
        ]
    )
    executor = ScriptedExecutor(
        [ToolResult("generated files", workspace_may_have_changed=True)]
    )
    agent = CodingAgent(model, FakeIO(), [], executor)

    result = await agent.run("Generate a project.", "Be careful.")

    assert result.status == "unverified"
    assert result.verification_command is None
    assert "could not be verified" in result.text.lower()


async def test_streamed_completion_claims_are_hidden_until_verification_gate_accepts():
    edit = ToolCall("edit-1", "edit_file", "{}")
    read = ToolCall("read-1", "read_file", "{}")
    turns = iter(
        [
            assistant_turn(tool_calls=(edit,)),
            assistant_turn("All tests passed. I will inspect the file.", (read,)),
            assistant_turn("All tests passed."),
            assistant_turn("The fix is verified."),
            assistant_turn("Everything succeeded."),
        ]
    )

    class StreamingModel:
        async def complete(self, messages, tools, on_text=None):
            turn = next(turns)
            if turn.text:
                assert on_text is not None
                await on_text(turn.text)
            return turn

    io = FakeIO()
    agent = CodingAgent(
        StreamingModel(),
        io,
        [],
        ScriptedExecutor(
            [ToolResult("edited", changed_files=("app.py",)), ToolResult("source")]
        ),
    )

    result = await agent.run("Fix the app.", "Be careful.")

    assert result.status == "unverified"
    assert result.text in io.texts
    assert all("pass" not in text.lower() for text in io.texts)
    assert all("succeed" not in text.lower() for text in io.texts)
