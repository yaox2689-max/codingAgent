import pytest
from fakes import FakeIO, FakeModel, ScriptedExecutor, assistant_turn

from coding_agent.agent import AgentState, CodingAgent, ToolCall, ToolResult
from coding_agent.compaction import compact_context, repair_interrupted_tools

pytestmark = pytest.mark.asyncio


async def test_compact_preserves_recent_tool_groups_and_unverified_state():
    recent = assistant_turn(tool_calls=(ToolCall("r", "read_file", "{}"),)).message
    state = AgentState(
        [
            {"role": "system", "content": "Project instructions"},
            {"role": "user", "content": "Old task"},
            {"role": "assistant", "content": "x" * 12000},
            {"role": "user", "content": "Recent task"},
            recent,
            {"role": "tool", "tool_call_id": "r", "content": "file"},
            {"role": "assistant", "content": "Read it"},
        ],
        changed_files={"app.py"},
        workspace_dirty=True,
    )
    model = FakeModel([assistant_turn("Summary of the old task.")])

    await compact_context(state, model, budget_chars=8000)

    assert state.messages[0] == {"role": "system", "content": "Project instructions"}
    assert state.messages[-4:] == [
        {"role": "user", "content": "Recent task"},
        recent,
        {"role": "tool", "tool_call_id": "r", "content": "file"},
        {"role": "assistant", "content": "Read it"},
    ]
    assert "Summary of the old task." in state.messages[1]["content"]
    assert state.workspace_dirty and state.changed_files == {"app.py"}


async def test_repair_inserts_missing_results_before_followup():
    state = AgentState(
        [
            {"role": "system", "content": "instructions"},
            assistant_turn(
                tool_calls=(
                    ToolCall("a", "edit_file", "{}"),
                    ToolCall("b", "read_file", "{}"),
                )
            ).message,
            {"role": "tool", "tool_call_id": "a", "content": "edited"},
        ]
    )
    repair_interrupted_tools(state)
    assert state.messages[-1]["tool_call_id"] == "b"
    assert "interrupted" in state.messages[-1]["content"].lower()
    assert state.workspace_dirty


async def test_compaction_can_continue_one_long_tool_using_task():
    call = assistant_turn(tool_calls=(ToolCall("latest", "read_file", "{}"),)).message
    state = AgentState(
        [
            {"role": "system", "content": "instructions"},
            {"role": "user", "content": "Fix this project"},
            assistant_turn(tool_calls=(ToolCall("old", "read_file", "{}"),)).message,
            {"role": "tool", "tool_call_id": "old", "content": "x" * 12000},
            call,
            {"role": "tool", "tool_call_id": "latest", "content": "recent evidence"},
        ],
        workspace_dirty=True,
    )
    await compact_context(
        state,
        FakeModel([assistant_turn("Old findings and pending verification.")]),
        budget_chars=8000,
    )
    assert state.messages[-3]["content"] == "Fix this project"
    assert state.messages[-2] == call
    assert state.messages[-1]["tool_call_id"] == "latest"
    assert state.workspace_dirty


async def test_loop_saves_completed_tool_result_before_provider_failure():
    class BrokenModel(FakeModel):
        async def complete(self, messages, tools, on_text=None):
            if not self.turns:
                raise RuntimeError("offline provider error")
            return await super().complete(messages, tools, on_text)

    saved = []
    from copy import deepcopy

    def save(state):
        saved.append(deepcopy(state))

    edit = ToolCall("a", "edit_file", "{}")
    agent = CodingAgent(
        BrokenModel([assistant_turn(tool_calls=(edit,))]),
        FakeIO(),
        [],
        ScriptedExecutor([ToolResult("edited", changed_files=("app.py",))]),
        on_state=save,
    )
    state = AgentState([{"role": "system", "content": "instructions"}])
    with pytest.raises(RuntimeError, match="provider"):
        await agent.run_turn("Edit", state)
    assert saved[-1].messages[-1]["tool_call_id"] == "a"
    assert saved[-1].workspace_dirty
