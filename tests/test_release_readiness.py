import re
import subprocess
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _is_ignored(repository: Path, path: str) -> bool:
    result = subprocess.run(
        ["git", "check-ignore", "--quiet", "--", path],
        cwd=repository,
        check=False,
    )
    return result.returncode == 0


def test_private_env_variants_are_ignored_but_example_is_trackable(tmp_path: Path):
    subprocess.run(["git", "init", "--quiet"], cwd=tmp_path, check=True)
    (tmp_path / ".gitignore").write_text(
        (ROOT / ".gitignore").read_text(encoding="utf-8"),
        encoding="utf-8",
    )

    assert _is_ignored(tmp_path, ".env")
    assert _is_ignored(tmp_path, ".env.local")
    assert _is_ignored(tmp_path, ".envrc")
    assert not _is_ignored(tmp_path, ".env.example")


def test_env_example_contains_only_empty_assignments():
    assignments: list[tuple[str, str]] = []
    for raw_line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        assert separator == "="
        assignments.append((key, value))

    assert assignments == [("DEEPSEEK_API_KEY", "")]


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


def test_public_repository_files_exist_and_are_linked():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")

    assert (ROOT / "SECURITY.md").is_file()
    assert (ROOT / "CONTRIBUTING.md").is_file()
    assert (ROOT / ".editorconfig").is_file()
    assert "(SECURITY.md)" in readme
    assert "(CONTRIBUTING.md)" in readme


def test_ci_is_windows_only_least_privilege_and_sha_pinned():
    workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")

    assert re.findall(r"(?m)^\s*runs-on:\s*(\S+)\s*$", workflow) == [
        "windows-2022"
    ]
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

    uses = re.findall(r"uses:\s*[^@\s]+@([^\s#]+)", workflow)
    assert uses
    assert all(re.fullmatch(r"[0-9a-f]{40}", revision) for revision in uses)
    assert (
        "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1"
        in workflow
    )
    assert (
        "astral-sh/setup-uv@c771a70e6277c0a99b617c7a806ffedaca235ff9"
        in workflow
    )


def test_dependabot_monitors_python_and_actions():
    config = (ROOT / ".github/dependabot.yml").read_text(encoding="utf-8")

    for ecosystem in ("pip", "github-actions"):
        entry = re.search(
            rf'(?s)package-ecosystem:\s*"{ecosystem}".*?schedule:\s*\n'
            r'\s+interval:\s*"weekly"',
            config,
        )
        assert entry
