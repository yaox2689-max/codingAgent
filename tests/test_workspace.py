import os
import subprocess

import pytest

from coding_agent.workspace import Workspace


def test_resolve_existing_and_new_files(tmp_path):
    root = tmp_path / "src"
    root.mkdir()
    (root / "main.py").touch()
    workspace = Workspace(root / ".")
    assert workspace.root == root.resolve()
    assert workspace.resolve("main.py") == root / "main.py"
    assert workspace.resolve("new.py", for_write=True) == root / "new.py"
    for invalid in ["../other", "nested/../main.py", str(tmp_path / "other")]:
        with pytest.raises(ValueError):
            workspace.resolve(invalid)
    with pytest.raises((ValueError, OSError)):
        workspace.resolve("missing/new.py", for_write=True)


@pytest.mark.parametrize("name", [".git", ".git/config", "repo/.GIT/refs/head"])
def test_git_metadata_writes_denied(tmp_path, name):
    target = tmp_path / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.touch()
    with pytest.raises(ValueError):
        Workspace(tmp_path).resolve(name, for_write=True)


def test_external_directory_link_denied_for_read_and_creation(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "existing").touch()
    link = root / "link"
    if os.name == "nt":
        subprocess.run(
            ["cmd", "/d", "/c", "mklink", "/J", str(link), str(outside)], check=True
        )
    else:
        link.symlink_to(outside, target_is_directory=True)
    workspace = Workspace(root)
    with pytest.raises(ValueError):
        workspace.resolve("link/existing")
    with pytest.raises(ValueError):
        workspace.resolve("link/new", for_write=True)


def test_summary_shows_root_top_level_and_git_status(tmp_path):
    assert "empty" in Workspace(tmp_path).summary().lower()
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "todo.txt").write_text("private contents")
    summary = Workspace(tmp_path).summary()
    assert str(tmp_path.resolve()) in summary
    assert "todo.txt" in summary
    assert "?? todo.txt" in summary
    assert "private contents" not in summary
