import hashlib
import subprocess

import pytest
from pydantic import ValidationError

from coding_agent.tools import (
    ListFilesInput,
    ReadFileInput,
    RunCommandInput,
    tool_definitions,
)
from coding_agent.tools.files import list_files, read_file
from coding_agent.workspace import Workspace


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
