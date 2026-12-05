import subprocess
import tomllib
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _is_ignored(path: str) -> bool:
    result = subprocess.run(
        ["git", "check-ignore", "--quiet", "--", path],
        cwd=ROOT,
        check=False,
    )
    return result.returncode == 0


def test_private_env_variants_are_ignored_but_example_is_trackable():
    assert _is_ignored(".env")
    assert _is_ignored(".env.local")
    assert _is_ignored(".envrc")
    assert not _is_ignored(".env.example")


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
