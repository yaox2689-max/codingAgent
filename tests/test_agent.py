import pytest
from fakes import FakeIO, FakeModel, ScriptedExecutor, assistant_turn

from coding_agent.agent import AgentResult, CodingAgent, ToolCall, ToolResult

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
