import pytest

from coding_agent.telemetry import RunMetrics, TokenUsage


def test_usage_counts_cached_tokens_once():
    assert TokenUsage(12, 3, 4).total_tokens == 15
    with pytest.raises(ValueError):
        TokenUsage(-1, 0)


@pytest.mark.parametrize(
    "record", [{"model_calls": True}, {"model_seconds": float("nan")}, {"extra": 0}]
)
def test_metrics_reject_invalid_persisted_data(record):
    with pytest.raises(ValueError):
        RunMetrics.from_dict(record)


@pytest.mark.asyncio
async def test_child_and_follow_up_share_usage_and_per_turn_budget():
    from dataclasses import replace

    from fakes import FakeIO, FakeModel, ScriptedExecutor, assistant_turn

    from coding_agent.agent import AgentState, CodingAgent, ToolCall, ToolResult
    from coding_agent.telemetry import ModelBudgetExceeded

    private = "private content"
    call = ToolCall("one", "review", private)
    raw = FakeModel(
        [
            assistant_turn(tool_calls=(call,)),
            replace(assistant_turn(private), usage=TokenUsage(8, 2, 3)),
            assistant_turn("done"),
        ]
    )
    events = []

    async def execute(_):
        child = CodingAgent(agent.model, FakeIO(), [], ScriptedExecutor([]))
        result = await child.run(private, private)
        return ToolResult(result.text)

    agent = CodingAgent(
        raw,
        FakeIO(),
        [{"function": {"name": "review"}}],
        execute,
        max_model_calls=2,
        on_event=events.append,
    )
    state = AgentState([])
    with pytest.raises(ModelBudgetExceeded):
        await agent.run_turn(private, state)
    assert state.metrics.model_calls == 2
    assert state.metrics.usage_reported_calls == 1
    assert state.metrics.input_tokens == 8
    assert state.metrics.cached_input_tokens == 3
    assert state.metrics.tool_calls == 1
    assert private not in repr(events)
    await agent.run_turn(private, state)
    assert state.metrics.model_calls == 3


@pytest.mark.asyncio
async def test_summary_consumes_budget_before_next_request():
    from fakes import FakeIO, FakeModel, ScriptedExecutor, assistant_turn

    from coding_agent.agent import AgentState, CodingAgent
    from coding_agent.telemetry import ModelBudgetExceeded

    model = FakeModel([assistant_turn("summary")])
    state = AgentState(
        [
            {"role": "system", "content": "Help."},
            {"role": "user", "content": "Previous task"},
            {"role": "assistant", "content": "x" * 5000},
        ]
    )
    agent = CodingAgent(
        model,
        FakeIO(),
        [],
        ScriptedExecutor([]),
        max_model_calls=1,
        context_budget_chars=1000,
    )
    with pytest.raises(ModelBudgetExceeded):
        await agent.run_turn("New task", state)
    assert (
        state.metrics.compactions
        == state.metrics.model_calls
        == len(model.messages)
        == 1
    )


@pytest.mark.asyncio
async def test_cancelled_request_counts_failure_without_logging_message():
    import asyncio
    from unittest.mock import AsyncMock

    from coding_agent.telemetry import ModelTelemetry

    events = []
    model = AsyncMock()
    model.complete.side_effect = asyncio.CancelledError("private")
    wrapped = ModelTelemetry(model, events.append)
    with pytest.raises(asyncio.CancelledError):
        await wrapped.complete([], [])
    assert wrapped.metrics.failed_model_calls == wrapped.metrics.model_calls == 1
    assert events[-1]["error_type"] == "CancelledError"
    assert "private" not in repr(events)
