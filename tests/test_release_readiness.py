import re
import subprocess
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _is_ignored(repository: Path, path: str) -> bool:
    result = subprocess.run(
        ["git", "check-ignore", "--quiet", "--", path],
        cwd=repository,
        check=False,
    )
    return result.returncode == 0


def _read_empty_env_keys(path: Path) -> set[str]:
    keys: set[str] = set()
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        if separator != "=" or not key:
            raise AssertionError("Each env example entry must use the KEY= form")
        if value:
            raise AssertionError(f"{key} must have an empty example value")
        if key in keys:
            raise AssertionError(f"{key} must appear only once")
        keys.add(key)
    return keys


def test_private_env_variants_are_ignored_but_example_is_trackable(tmp_path: Path):
    subprocess.run(["git", "init", "--quiet"], cwd=tmp_path, check=True)
    (tmp_path / ".gitignore").write_text(
        (ROOT / ".gitignore").read_text(encoding="utf-8"),
        encoding="utf-8",
    )

    assert _is_ignored(tmp_path, ".env")
    assert _is_ignored(tmp_path, ".env.local")
    assert _is_ignored(tmp_path, ".envrc")
    assert _is_ignored(tmp_path, ".idea/workspace.xml")
    assert not _is_ignored(tmp_path, ".env.example")


def test_env_example_contains_only_empty_assignments():
    keys = _read_empty_env_keys(ROOT / ".env.example")

    assert keys == {"DEEPSEEK_API_KEY"}


def test_nonempty_env_template_failure_does_not_echo_the_value(tmp_path: Path):
    synthetic_value = "synthetic-secret-that-must-not-appear"
    template = tmp_path / ".env.example"
    template.write_text(
        f"DEEPSEEK_API_KEY={synthetic_value}\n",
        encoding="utf-8",
    )

    with pytest.raises(AssertionError) as error:
        _read_empty_env_keys(template)

    assert synthetic_value not in str(error.value)
    assert str(error.value) == "DEEPSEEK_API_KEY must have an empty example value"


def test_apache_license_is_consistent():
    metadata = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    license_text = (ROOT / "LICENSE").read_text(encoding="utf-8")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")

    assert metadata["project"]["license"] == "Apache-2.0"
    assert "Apache License" in license_text
    assert "Version 2.0" in license_text
    assert "Apache-2.0" in readme


def test_readme_does_not_embed_the_maintainers_workspace_path():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")

    assert str(ROOT) not in readme
    assert '$agentRoot = "C:\\path\\to\\CodingAgent"' in readme


def test_readme_setup_preserves_an_existing_env_file(tmp_path: Path):
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    setup_blocks = re.findall(r"(?s)```powershell\n(.*?)\n```", readme)
    copy_commands = [
        line.strip()
        for block in setup_blocks
        for line in block.splitlines()
        if "Copy-Item .env.example .env" in line
    ]
    assert copy_commands, "README must include environment initialization instructions"
    (tmp_path / ".env.example").write_text(
        "DEEPSEEK_API_KEY=\n",
        encoding="utf-8",
    )
    existing = "EXISTING_SETTING=keep-this-value\n"
    (tmp_path / ".env").write_text(existing, encoding="utf-8")

    for copy_command in copy_commands:
        subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", copy_command],
            cwd=tmp_path,
            check=True,
        )
        assert (tmp_path / ".env").read_text(encoding="utf-8") == existing


def test_public_repository_files_exist_and_are_linked():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")

    assert (ROOT / "SECURITY.md").is_file()
    assert (ROOT / "CONTRIBUTING.md").is_file()
    assert (ROOT / ".editorconfig").is_file()
    assert "(SECURITY.md)" in readme
    assert "(CONTRIBUTING.md)" in readme


def test_ci_is_windows_only_least_privilege_and_sha_pinned():
    workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")

    assert set(re.findall(r"(?m)^\s*runs-on:\s*(\S+)\s*$", workflow)) == {
        "windows-2022"
    }
    for version in ("3.12", "3.13", "3.14"):
        assert f'"{version}"' in workflow
    assert re.search(r"(?m)^permissions:\s*\{\}\s*$", workflow)
    assert re.search(r"(?m)^\s+contents:\s*read\s*$", workflow)
    assert re.search(r"(?m)^\s+persist-credentials:\s*false\s*$", workflow)

    for command in (
        "uv sync --locked --all-groups",
        "uv run pytest -q",
        "uv run ruff check .",
        "uv run ty check",
        "uv build",
    ):
        assert command in workflow

    uses = re.findall(r"uses:\s*([^@\s]+)@([^\s#]+)", workflow)
    assert {action for action, _revision in uses} == {
        "actions/checkout",
        "actions/upload-artifact",
        "astral-sh/setup-uv",
    }
    assert all(
        re.fullmatch(r"[0-9a-f]{40}", revision) for _action, revision in uses
    )


def test_only_successful_main_pushes_can_deliver_distributions():
    workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    checks, _, delivery = workflow.partition("\n    deliver:\n")

    assert "actions/upload-artifact@" not in checks
    assert re.search(r"(?m)^        needs: test$", delivery)
    assert re.search(
        r"(?m)^        if: github.event_name == 'push' && github.ref == 'refs/heads/main'$",
        delivery,
    )
    assert "actions/upload-artifact@" in delivery
    assert "if-no-files-found: error" in delivery


def test_dependabot_monitors_python_and_actions():
    config = (ROOT / ".github/dependabot.yml").read_text(encoding="utf-8")
    blocks = {
        match.group(1): match.group(2)
        for match in re.finditer(
            r'(?ms)^    - package-ecosystem:\s*"([^"]+)"\s*\n'
            r"(.*?)(?=^    - package-ecosystem:|\Z)",
            config,
        )
    }

    assert set(blocks) == {"uv", "github-actions"}
    for block in blocks.values():
        assert re.search(
            r'(?m)^      schedule:\s*\n^          interval:\s*"weekly"\s*$',
            block,
        )
