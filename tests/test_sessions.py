import pytest

from coding_agent.agent import AgentState
from coding_agent.sessions import SessionError, SessionStore
from coding_agent.workspace import Workspace


def test_round_trip_and_lock(tmp_path):
    store = SessionStore(Workspace(tmp_path))
    key = store.create("model")
    state = AgentState(
        [{"role": "user", "content": "hello"}], {"a"}, workspace_dirty=True
    )
    store.save(key, state, "model")
    assert store.load(key) == (state, "model")
    assert store.latest() == key
    with store.lock(key), pytest.raises(SessionError), store.lock(key):
        pass


def test_invalid_session_record_and_identifier(tmp_path):
    store = SessionStore(Workspace(tmp_path))
    with pytest.raises(SessionError):
        store.load("../escape")
    key = store.create("model")
    row = store.read_record(key, ".json")
    row["state"]["last_call"] = "bad"
    store.write_record(key, ".json", row)
    with pytest.raises(SessionError):
        store.load(key)


def test_invalid_listing_and_tool_result(tmp_path):
    store = SessionStore(Workspace(tmp_path))
    key = store.create("model")
    row = store.read_record(key, ".json")
    row["state"]["messages"] = [
        {"role": "tool", "tool_call_id": "unknown", "content": "bad"}
    ]
    store.write_record(key, ".json", row)
    with pytest.raises(SessionError):
        store.load(key)
    row.pop("updated")
    store.write_record(key, ".json", row)
    with pytest.raises(SessionError):
        store.list_sessions()


def test_lock_excludes_other_process(tmp_path):
    import subprocess
    import sys

    store = SessionStore(Workspace(tmp_path))
    key = store.create("model")
    script = """
from pathlib import Path
import sys
from coding_agent.workspace import Workspace
from coding_agent.sessions import SessionError, SessionStore
store = SessionStore(Workspace(Path(sys.argv[1])))
try:
    with store.lock(sys.argv[2]):
        pass
except SessionError:
    sys.exit(3)
"""
    command = [sys.executable, "-c", script, str(tmp_path), key]
    with store.lock(key):
        assert subprocess.run(command, timeout=10, check=False).returncode == 3
    assert subprocess.run(command, timeout=10, check=False).returncode == 0


def test_state_ignored_in_target_repository(tmp_path):
    import subprocess

    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)
    store = SessionStore(Workspace(tmp_path))
    store.create("model")
    (tmp_path / "visible.txt").touch()
    status = subprocess.check_output(
        ["git", "-C", str(tmp_path), "status", "--short", "--untracked-files=all"],
        text=True,
    )
    assert status.splitlines() == ["?? visible.txt"]


def test_existing_private_ignore_is_preserved(tmp_path):
    directory = tmp_path / ".coding-agent" / "state"
    directory.mkdir(parents=True)
    ignore = directory / ".gitignore"
    ignore.write_bytes(b"# custom rule\n")
    with pytest.raises(SessionError):
        SessionStore(Workspace(tmp_path))
    assert ignore.read_bytes() == b"# custom rule\n"
