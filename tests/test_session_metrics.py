import json

import pytest

from coding_agent.agent import AgentState
from coding_agent.sessions import SessionError, SessionStore
from coding_agent.telemetry import RunMetrics
from coding_agent.workspace import Workspace


def test_metrics_round_trip_and_legacy_records_default_to_zero(tmp_path):
    store = SessionStore(Workspace(tmp_path))
    identifier = store.create("model")
    state = AgentState(
        [], metrics=RunMetrics(model_calls=2, input_tokens=12, output_tokens=3)
    )
    store.save(identifier, state, "model")
    restored, _ = store.load(identifier)
    assert restored.metrics == RunMetrics(
        model_calls=2, input_tokens=12, output_tokens=3
    )
    row = store.read_record(identifier, ".json")
    row["state"].pop("metrics")
    store.write_record(identifier, ".json", row)
    assert store.load(identifier)[0].metrics == RunMetrics()


def test_invalid_saved_metrics_fail_concisely(tmp_path):
    store = SessionStore(Workspace(tmp_path))
    identifier = store.create("model")
    row = store.read_record(identifier, ".json")
    row["state"]["metrics"] = {"model_calls": -1}
    store.write_record(identifier, ".json", row)
    with pytest.raises(SessionError, match="metric"):
        store.load(identifier)


def test_trace_omits_prompt_arguments_and_error_messages(tmp_path):
    store = SessionStore(Workspace(tmp_path))
    identifier = store.create("model")
    store.append_event(
        identifier,
        {
            "event": "tool_completed",
            "tool": "read_file",
            "is_error": False,
            "prompt": "synthetic-private-prompt",
            "arguments": {"api_key": "synthetic-key"},
            "error_message": "synthetic-secret-diagnostic",
        },
    )
    trace = store.read_events(identifier, limit=10)
    assert trace["events"][0]["tool"] == "read_file"
    assert "synthetic" not in json.dumps(trace)
    assert "timestamp" in trace["events"][0]


def test_trace_reader_handles_interrupted_tail_and_retains_recent_events(tmp_path):
    store = SessionStore(Workspace(tmp_path))
    identifier = store.create("model")
    for count in range(4):
        store.append_event(identifier, {"event": "model_started", "model_call": count})
    path = store.directory / f"{identifier}.events.jsonl"
    with path.open("ab") as stream:
        stream.write(b'{"event":')
    trace = store.read_events(identifier, limit=2)
    assert [event["model_call"] for event in trace["events"]] == [2, 3]
    assert trace["partial"]
