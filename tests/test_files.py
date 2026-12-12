import hashlib
import json
import os
import stat
import subprocess
import tempfile
from pathlib import Path

import pytest
from fakes import FakeIO, FakeModel, assistant_turn
from pydantic import ValidationError

from coding_agent.agent import CodingAgent, ToolCall
from coding_agent.tools import (
    EditFileInput,
    ListFilesInput,
    ReadFileInput,
    RunCommandInput,
    files,
    tool_definitions,
)
from coding_agent.tools.files import list_files, read_file
from coding_agent.workspace import Workspace


def test_edit_preserves_external_changes_during_checkpoint_journaling(tmp_path):
    from coding_agent.checkpoints import CheckpointManager
    from coding_agent.sessions import SessionStore

    workspace = Workspace(tmp_path)
    target = tmp_path / "app.txt"
    target.write_bytes(b"original")
    store = SessionStore(workspace)

    class ConcurrentCheckpoint(CheckpointManager):
        def before_edit(self, relative_path, expected_after=None):
            super().before_edit(relative_path, expected_after)
            target.write_bytes(b"user saved during checkpoint")

    manager = ConcurrentCheckpoint(store, store.create("model"), workspace)
    manager.begin_turn("Change a file")
    result = files.edit_file(
        workspace,
        EditFileInput(
            path="app.txt",
            old_text="original",
            new_text="agent change",
            expected_sha256=hashlib.sha256(b"original").hexdigest(),
        ),
        checkpoints=manager,
    )
    assert result.is_error
    assert target.read_bytes() == b"user saved during checkpoint"
    assert manager.recover() == ()


def test_discovery_filters_and_limits(tmp_path):
    for directory in [
        ".git",
        ".venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        "build",
        "dist",
    ]:
        (tmp_path / directory).mkdir()
        (tmp_path / directory / "hidden").touch()
    for name in ["a", "b", "src/lib/c"]:
        child = tmp_path / name
        child.parent.mkdir(parents=True, exist_ok=True)
        child.touch()
    ws = Workspace(tmp_path)
    assert set(list_files(ws, ListFilesInput()).content.splitlines()) == {
        "a",
        "b",
        "src/lib/c",
    }
    assert set(list_files(ws, ListFilesInput(max_depth=1)).content.splitlines()) == {
        "a",
        "b",
    }
    limited = list_files(ws, ListFilesInput(max_results=1)).content.splitlines()
    assert len(limited) == 2
    assert "truncated" in limited[-1].lower()


def test_git_listing_tracks_ignored_and_non_ascii_names(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / ".gitignore").write_text("*.tmp\n")
    for name in ["added.tmp", "ignored.tmp", "目录.txt"]:
        (tmp_path / name).touch()
    subprocess.run(["git", "add", "-f", "added.tmp"], cwd=tmp_path, check=True)
    result = list_files(Workspace(tmp_path), ListFilesInput())
    assert set(result.content.splitlines()) == {".gitignore", "added.tmp", "目录.txt"}


def test_read_range_has_numbered_text_byte_hash_and_total(tmp_path):
    data = b"one\r\ntwo\r\nthree"
    (tmp_path / "f").write_bytes(data)
    result = read_file(
        Workspace(tmp_path), ReadFileInput(path="f", start_line=2, end_line=2)
    )
    assert not result.is_error
    assert "2: two" in result.content and "one" not in result.content
    assert "Total lines: 3" in result.content
    assert hashlib.sha256(data).hexdigest() in result.content


@pytest.mark.parametrize("data", ["x\n" * 401, "界" * 30_000])
def test_read_limits_total_encoded_output(tmp_path, data):
    (tmp_path / "f").write_bytes(data.encode())
    result = read_file(Workspace(tmp_path), ReadFileInput(path="f"))
    assert len(result.content.encode()) <= 65536
    assert "Truncated: true" in result.content
    assert "401: x" not in result.content


@pytest.mark.parametrize("data", [b"plain\x00text", b"\xff", b"\x01\x02\x03"])
def test_binary_returns_error(tmp_path, data):
    (tmp_path / "blob").write_bytes(data)
    assert read_file(Workspace(tmp_path), ReadFileInput(path="blob")).is_error


def test_tool_schemas_and_review_mode():
    tools = {
        t["function"]["name"]: t["function"]["parameters"] for t in tool_definitions()
    }
    assert set(tools) == {
        "get_file_outline",
        "find_symbols",
        "list_files",
        "read_file",
        "search_text",
        "edit_file",
        "run_command",
    }
    assert all(schema["additionalProperties"] is False for schema in tools.values())
    assert {t["function"]["name"] for t in tool_definitions(False)} == set(tools) - {
        "edit_file"
    }
    with pytest.raises(ValidationError):
        RunCommandInput(command="pwd", purpose="inspect", timeout_seconds=901)
    with pytest.raises(ValidationError):
        ReadFileInput(path="f", start_line=3, end_line=2)


def test_edit_creates_utf8_file(tmp_path):
    target = tmp_path / "new.txt"
    result = files.edit_file(
        Workspace(tmp_path),
        EditFileInput(path=target.name, old_text="", new_text="你好\n"),
    )

    assert not result.is_error
    assert target.read_bytes() == "你好\n".encode()
    assert result.changed_files == (target.name,)
    assert "--- /dev/null\n+++ b/new.txt\n" in result.content
    assert "+你好\n" in result.content


def test_edit_reports_creation_of_empty_file(tmp_path):
    target = tmp_path / "empty.txt"
    result = files.edit_file(
        Workspace(tmp_path), EditFileInput(path=target.name, old_text="", new_text="")
    )

    assert not result.is_error
    assert target.read_bytes() == b""
    assert result.changed_files == ("empty.txt",)
    assert hashlib.sha256(b"").hexdigest() in result.content
    assert "diff --git a/empty.txt b/empty.txt\nnew file mode " in result.content


def test_edit_creation_rejects_explicit_null_hash(tmp_path):
    input = EditFileInput.model_validate_json(
        '{"path":"new.txt","old_text":"","new_text":"after","expected_sha256":null}'
    )

    result = files.edit_file(Workspace(tmp_path), input)

    assert result.is_error
    assert "expected_sha256" in result.content
    assert result.changed_files == ()
    assert not list(tmp_path.iterdir())


def test_edit_replaces_unique_match_and_reports_diff_and_hash(tmp_path):
    directory = tmp_path / "src"
    directory.mkdir()
    target = directory / "f.txt"
    original = b"left\r\nbefore\r\nright"
    expected = b"left\r\nafter\r\nright"
    target.write_bytes(original)
    target.chmod(0o640)
    mode = stat.S_IMODE(target.stat().st_mode)

    result = files.edit_file(
        Workspace(tmp_path),
        EditFileInput(
            path="src/f.txt",
            old_text="before",
            new_text="after",
            expected_sha256=hashlib.sha256(original).hexdigest(),
        ),
    )

    assert not result.is_error
    assert target.read_bytes() == expected
    assert stat.S_IMODE(target.stat().st_mode) == mode
    assert result.changed_files == ("src/f.txt",)
    assert "--- a/src/f.txt\n+++ b/src/f.txt\n@@ " in result.content
    assert "-before\r\n+after\r\n" in result.content
    assert " right\n\\ No newline at end of file\n" in result.content
    assert hashlib.sha256(expected).hexdigest() in result.content


@pytest.mark.parametrize(
    ("original", "old_text", "stale", "message", "excerpt"),
    [
        (b"actual\r\n", "missing", False, "no exact match", "actual"),
        (b"word\nword\n", "word", False, "multiple exact matches", "word"),
        (b"aaaa", "aaa", False, "multiple exact matches", "aaaa"),
        (b"actual\r\n", "actual", True, "re-read", ""),
    ],
)
def test_edit_rejects_unsafe_replacement(
    tmp_path, original, old_text, stale, message, excerpt
):
    target = tmp_path / "f.txt"
    target.write_bytes(original)
    read_version = b"prior" if stale else original
    result = files.edit_file(
        Workspace(tmp_path),
        EditFileInput(
            path=target.name,
            old_text=old_text,
            new_text="replacement",
            expected_sha256=hashlib.sha256(read_version).hexdigest(),
        ),
    )

    assert result.is_error
    assert message in result.content.lower()
    assert excerpt in result.content
    assert result.changed_files == ()
    assert target.read_bytes() == original
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize(
    ("exists", "old_text", "hash_fields"),
    [
        (True, "before", {}),
        (False, "before", {}),
        (False, "", {"expected_sha256": "0" * 64}),
    ],
)
def test_edit_requires_creation_or_hash_preconditions(
    tmp_path, exists, old_text, hash_fields
):
    target = tmp_path / "f.txt"
    if exists:
        target.write_bytes(b"before")

    result = files.edit_file(
        Workspace(tmp_path),
        EditFileInput(
            path=target.name,
            old_text=old_text,
            new_text="after",
            **hash_fields,
        ),
    )

    assert result.is_error
    assert result.changed_files == ()
    if exists:
        assert target.read_bytes() == b"before"
    else:
        assert not target.exists()


def test_edit_replace_failure_keeps_original_and_removes_temp_file(
    tmp_path, monkeypatch
):
    target = tmp_path / "f.txt"
    target.write_bytes(b"before")

    def fail_replace(source, destination):
        assert Path(destination) == target
        staged = Path(source)
        assert staged != target
        assert staged.parent == target.parent
        assert staged.read_bytes() == b"after"
        assert target.read_bytes() == b"before"
        raise OSError("simulated replace failure")

    monkeypatch.setattr(os, "replace", fail_replace)
    result = files.edit_file(
        Workspace(tmp_path),
        EditFileInput(
            path=target.name,
            old_text="before",
            new_text="after",
            expected_sha256=hashlib.sha256(b"before").hexdigest(),
        ),
    )

    assert result.is_error
    assert "simulated replace failure" in result.content
    assert result.changed_files == ()
    assert target.read_bytes() == b"before"
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize("original", [None, b"before"])
def test_edit_does_not_overwrite_newer_file(tmp_path, monkeypatch, original):
    target = tmp_path / "f.txt"
    hash_fields = {}
    if original is not None:
        target.write_bytes(original)
        hash_fields["expected_sha256"] = hashlib.sha256(original).hexdigest()

    make_temp = tempfile.NamedTemporaryFile

    def change_target_then_make_temp(*args, **kwargs):
        target.write_bytes(b"concurrent update")
        return make_temp(*args, **kwargs)

    monkeypatch.setattr(tempfile, "NamedTemporaryFile", change_target_then_make_temp)
    result = files.edit_file(
        Workspace(tmp_path),
        EditFileInput(
            path=target.name,
            old_text="" if original is None else "before",
            new_text="after",
            **hash_fields,
        ),
    )

    assert result.is_error
    assert result.changed_files == ()
    assert target.read_bytes() == b"concurrent update"
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("invalid", "field"),
    [
        ({"new_text": 42}, "new_text"),
        ({"expected_sha256": "invalid"}, "expected_sha256"),
        ({"replace_all": True}, "replace_all"),
    ],
)
async def test_edit_input_validation_is_visible_to_model(tmp_path, invalid, field):
    workspace = Workspace(tmp_path)
    arguments = {"path": "new.txt", "old_text": "", "new_text": "new", **invalid}
    call = ToolCall("edit-1", "edit_file", json.dumps(arguments))
    model = FakeModel(
        [assistant_turn(tool_calls=(call,)), assistant_turn("Understood.")]
    )
    io = FakeIO()

    async def execute_edit(call):
        # Exercise the agent's error handling while the dispatcher is still pending.
        input = EditFileInput.model_validate_json(call.arguments_json)
        return files.edit_file(workspace, input)

    await CodingAgent(model, io, tool_definitions(), execute_edit).run("Edit", "Task")

    assert io.tool_results[0].is_error
    assert not list(tmp_path.iterdir())
    message = model.messages[1][-1]
    assert message["role"] == "tool"
    assert message["tool_call_id"] == call.id
    assert "validation error" in message["content"].lower()
    assert field in message["content"]


def test_edit_result_bounds_a_huge_single_line_diff(tmp_path):
    original = "START" + "a" * 100_000 + "\n"
    target = tmp_path / "large.txt"
    target.write_text(original, encoding="utf-8", newline="")

    result = files.edit_file(
        Workspace(tmp_path),
        EditFileInput(
            path="large.txt",
            old_text="START",
            new_text="BEGIN",
            expected_sha256=hashlib.sha256(original.encode()).hexdigest(),
        ),
    )

    assert not result.is_error
    assert len(result.content.encode("utf-8")) <= 64 * 1024
    assert "SHA-256:" in result.content
    assert "omitted" in result.content.lower()
