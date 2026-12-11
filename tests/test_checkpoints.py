import pytest

from coding_agent.checkpoints import CheckpointError, CheckpointManager
from coding_agent.sessions import SessionStore
from coding_agent.workspace import Workspace


def test_conflict_and_restore(tmp_path):
    workspace = Workspace(tmp_path)
    store = SessionStore(workspace)
    manager = CheckpointManager(store, store.create("model"), workspace)
    path = tmp_path / "example"
    manager.begin_turn("create file")
    manager.before_edit("example")
    path.write_bytes(b"created")
    manager.after_edit("example")
    key = manager.list_checkpoints()[0]["id"]
    path.write_bytes(b"user")
    with pytest.raises(CheckpointError):
        manager.rewind(key)
    assert path.read_bytes() == b"user"
    path.write_bytes(b"created")
    assert manager.rewind(key) == ("example",)
    assert not path.exists()


def test_rewind_preflights_multiple_turns_after_restart(tmp_path):
    workspace = Workspace(tmp_path)
    store = SessionStore(workspace)
    key = store.create("model")
    manager = CheckpointManager(store, key, workspace)
    a, b = tmp_path / "a", tmp_path / "b"
    a.write_bytes(b"original")
    manager.begin_turn("first")
    manager.before_edit("a")
    a.write_bytes(b"first")
    manager.after_edit("a")
    first = manager.list_checkpoints()[0]["id"]
    manager.begin_turn("second")
    for path in (a, b):
        manager.before_edit(path.name)
        path.write_bytes(b"second")
        manager.after_edit(path.name)
    manager = CheckpointManager(store, key, workspace)
    b.write_bytes(b"user edit")
    with pytest.raises(CheckpointError):
        manager.rewind(first)
    assert a.read_bytes() == b"second"
    b.write_bytes(b"second")
    manager.rewind(first)
    assert a.read_bytes() == b"original"
    assert not b.exists()
    assert manager.list_checkpoints() == []


def test_crashed_rewind_finishes_on_restart(tmp_path, monkeypatch):
    ws = Workspace(tmp_path)
    store = SessionStore(ws)
    key = store.create("model")
    manager = CheckpointManager(store, key, ws)
    manager.begin_turn("write")
    for name in ("a", "b"):
        manager.before_edit(name, expected_after=b"result")
        (tmp_path / name).write_bytes(b"result")
        manager.after_edit(name)
    original = manager._restore

    def interrupt(name, snapshot):
        original(name, snapshot)
        raise KeyboardInterrupt

    monkeypatch.setattr(manager, "_restore", interrupt)
    with pytest.raises(KeyboardInterrupt):
        manager.rewind(manager.list_checkpoints()[0]["id"])
    restarted = CheckpointManager(store, key, ws)
    restarted.recover()
    assert not (tmp_path / "a").exists()
    assert not (tmp_path / "b").exists()
    assert restarted.list_checkpoints() == []


def test_crashed_edit_rejects_unknown_data(tmp_path):
    ws = Workspace(tmp_path)
    store = SessionStore(ws)
    key = store.create("model")
    manager = CheckpointManager(store, key, ws)
    manager.begin_turn("write")
    manager.before_edit("a", expected_after=b"intended")
    path = tmp_path / "a"
    path.write_bytes(b"external")
    manager = CheckpointManager(store, key, ws)
    with pytest.raises(CheckpointError):
        manager.recover()
    assert path.read_bytes() == b"external"
    path.write_bytes(b"intended")
    manager.recover()
    manager.rewind(manager.list_checkpoints()[0]["id"])
    assert not path.exists()


def test_corrupt_checkpoint_rejected(tmp_path):
    ws = Workspace(tmp_path)
    store = SessionStore(ws)
    key = store.create("model")
    manager = CheckpointManager(store, key, ws)
    manager.begin_turn("edit")
    manager.before_edit("a", expected_after=b"hello")
    row = store.read_record(key, ".checkpoints")
    row["history"][0]["files"]["a"]["expected"] = "invalid base64!"
    store.write_record(key, ".checkpoints", row)
    with pytest.raises(CheckpointError):
        manager.list_checkpoints()


def test_rewind_rolls_back_partial_failure(tmp_path, monkeypatch):
    ws = Workspace(tmp_path)
    store = SessionStore(ws)
    manager = CheckpointManager(store, store.create("model"), ws)
    manager.begin_turn("write")
    for name in ("a", "b"):
        manager.before_edit(name, expected_after=b"created")
        (tmp_path / name).write_bytes(b"created")
        manager.after_edit(name)
    original = manager._restore

    def fail(name, snapshot):
        if name == "b" and snapshot is None:
            raise OSError("test failure")
        original(name, snapshot)

    monkeypatch.setattr(manager, "_restore", fail)
    with pytest.raises(CheckpointError):
        manager.rewind(manager.list_checkpoints()[0]["id"])
    assert (tmp_path / "a").read_bytes() == (tmp_path / "b").read_bytes() == b"created"
    assert len(manager.list_checkpoints()) == 1


def test_cancel_pending_edit_preserves_external_change_and_history(tmp_path):
    ws = Workspace(tmp_path)
    store = SessionStore(ws)
    key = store.create("model")
    manager = CheckpointManager(store, key, ws)
    manager.begin_turn("edit")
    file = tmp_path / "file"
    manager.before_edit("file", expected_after=b"first")
    file.write_bytes(b"first")
    manager.after_edit("file")
    manager.before_edit("file", expected_after=b"second")
    file.write_bytes(b"user edit")
    manager.cancel_edit("file")
    restarted = CheckpointManager(store, key, ws)
    assert restarted.recover() == ()
    assert file.read_bytes() == b"user edit"
    checkpoint = restarted.list_checkpoints()[0]["id"]
    with pytest.raises(CheckpointError):
        restarted.rewind(checkpoint)
    file.write_bytes(b"first")
    restarted.rewind(checkpoint)
    assert not file.exists()
