import asyncio
import shutil
import subprocess
import sys

import pytest

from coding_agent.tools import SearchTextInput
from coding_agent.tools.search import search_text
from coding_agent.workspace import Workspace


@pytest.fixture
def fake_rg(monkeypatch):
    spawn = asyncio.create_subprocess_exec

    def configure(stdout=b"", stderr=b"", exit_code=0):
        monkeypatch.setattr(shutil, "which", lambda _: sys.executable)

        async def run(executable, *args, **kwargs):
            script = (
                "import sys\n"
                f"sys.stdout.buffer.write({stdout!r})\n"
                f"sys.stderr.buffer.write({stderr!r})\n"
                f"sys.exit({exit_code})\n"
            )
            return await spawn(executable, "-c", script, *args, **kwargs)

        monkeypatch.setattr(asyncio, "create_subprocess_exec", run)

    return configure


@pytest.mark.asyncio
async def test_ripgrep_results_are_normalized(tmp_path, fake_rg):
    source = tmp_path / "src" / "my file.txt"
    source.parent.mkdir()
    source.write_bytes(b"one\r\nmatch: text\r\n")
    fake_rg(b"./src/my file.txt\x002:match: text\r\n")

    result = await search_text(Workspace(tmp_path), SearchTextInput(pattern="match"))

    assert not result.is_error
    assert result.content == "src/my file.txt:2:match: text"


@pytest.mark.asyncio
async def test_ripgrep_caps_total_matches_across_files(tmp_path, fake_rg):
    (tmp_path / "a.txt").write_bytes(b"hit\n" * 60)
    (tmp_path / "b.txt").write_bytes(b"hit\n" * 41)
    fake_rg(
        b"".join(
            f"{name}\x00{line}:hit\n".encode()
            for name, count in [("a.txt", 60), ("b.txt", 41)]
            for line in range(1, count + 1)
        )
    )

    result = await search_text(Workspace(tmp_path), SearchTextInput(pattern="hit"))
    *matches, marker = result.content.splitlines()

    assert len(matches) == 100
    assert matches[-1] == "b.txt:40:hit"
    assert "truncated" in marker.lower()


@pytest.mark.asyncio
async def test_ripgrep_regex_error_is_model_visible(tmp_path, fake_rg):
    fake_rg(stderr=b"regex parse error: unclosed character class\n", exit_code=2)
    result = await search_text(Workspace(tmp_path), SearchTextInput(pattern="["))

    assert result.is_error
    assert "regex parse error" in result.content


@pytest.mark.asyncio
async def test_ripgrep_binary_diagnostics_do_not_hide_valid_matches(tmp_path, fake_rg):
    line = b'match: binary file matches (found "\\0" byte around offset 0)'
    (tmp_path / "code.txt").write_bytes(line + b"\n")
    (tmp_path / "first.bin").write_bytes(b"\0match\n")
    (tmp_path / "last.bin").write_bytes(b"\0match\n")
    fake_rg(
        b'first.bin: binary file matches (found "\\0" byte around offset 0)\n'
        b"code.txt\x001:" + line + b"\n"
        b'last.bin: binary file matches (found "\\0" byte around offset 0)\n'
    )

    result = await search_text(Workspace(tmp_path), SearchTextInput(pattern="match"))

    assert not result.is_error
    assert result.content == f"code.txt:1:{line.decode()}"


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["ripgrep", "python"])
async def test_search_finds_text_with_glob_and_exclusions(
    tmp_path, monkeypatch, backend
):
    if backend == "python":
        monkeypatch.setattr(shutil, "which", lambda _: None)
    elif not shutil.which("rg"):
        pytest.skip("ripgrep is unavailable")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.txt").write_bytes(b"intro\r\nneedles: text\r\n")
    (tmp_path / "src" / "alternate.md").write_bytes(b"needles: other\n")
    (tmp_path / "src" / "binary.txt").write_bytes(b"needles: text\nline\x00\n")
    (tmp_path / "src" / "a-control.txt").write_bytes(b"needles: match\nno\x01\n")
    (tmp_path / "src" / "b-nonutf8.txt").write_bytes(b"needles: match\nno\xff\n")
    (tmp_path / "src" / "NODE_MODULES").mkdir()
    (tmp_path / "src" / "NODE_MODULES" / "hidden.txt").write_bytes(b"needles: hidden\n")
    (tmp_path / "outside.txt").write_bytes(b"needles: outside path\n")
    await asyncio.to_thread(
        subprocess.run, ["git", "init", "-q"], cwd=tmp_path, check=True
    )
    (tmp_path / ".gitignore").write_text("ignored.txt\n", encoding="utf-8")
    (tmp_path / "src" / "ignored.txt").write_bytes(b"needles: ignored\n")

    result = await search_text(
        Workspace(tmp_path),
        SearchTextInput(pattern="needle[s]:", path="src", glob="*.txt", max_results=1),
    )

    assert not result.is_error
    assert result.content == "src/main.txt:2:needles: text"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "pattern",
    ["[", "a{999999999999}", "(" * 2000 + "a" + ")" * 2000],
    ids=["syntax", "repeat-overflow", "nesting-depth"],
)
async def test_python_fallback_regex_error_is_model_visible(
    tmp_path, monkeypatch, pattern
):
    monkeypatch.setattr(shutil, "which", lambda _: None)
    result = await search_text(Workspace(tmp_path), SearchTextInput(pattern=pattern))

    assert result.is_error
    assert "regex" in result.content.lower()


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["ripgrep", "python"])
@pytest.mark.parametrize("tracked", [False, True], ids=["untracked", "tracked"])
async def test_explicit_file_respects_git_discovery(
    tmp_path, monkeypatch, backend, tracked
):
    if backend == "python":
        monkeypatch.setattr(shutil, "which", lambda _: None)
    elif not shutil.which("rg"):
        pytest.skip("ripgrep is unavailable")
    await asyncio.to_thread(
        subprocess.run, ["git", "init", "-q"], cwd=tmp_path, check=True
    )
    (tmp_path / ".gitignore").write_text("*.txt\n", encoding="utf-8")
    src = tmp_path / "src"
    src.mkdir()
    (src / "code.txt").write_bytes(b"match\n")
    if tracked:
        await asyncio.to_thread(
            subprocess.run,
            ["git", "add", "-f", "src/code.txt"],
            cwd=tmp_path,
            check=True,
        )

    result = await search_text(
        Workspace(tmp_path), SearchTextInput(pattern="match", path="src/code.txt")
    )

    assert not result.is_error
    assert result.content == ("src/code.txt:1:match" if tracked else "")


@pytest.mark.asyncio
async def test_search_bounds_large_matches(tmp_path, monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda _: None)
    line = "match " + "a" * 10_000
    (tmp_path / "large.txt").write_text((line + "\n") * 100, encoding="utf-8")

    result = await search_text(Workspace(tmp_path), SearchTextInput(pattern="match"))

    assert not result.is_error
    assert result.content.startswith("large.txt:1:")
    assert len(result.content) <= 64 * 1024
    assert "truncated" in result.content.lower()


@pytest.mark.asyncio
async def test_search_byte_limit_includes_the_marker_and_its_newline(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(shutil, "which", lambda _: None)
    line = "a" * 4096 + "\n"
    (tmp_path / "code.txt").write_text(
        line * 15 + "a" * 3887 + "\n" + "a\n", encoding="utf-8"
    )

    result = await search_text(Workspace(tmp_path), SearchTextInput(pattern="a"))

    assert not result.is_error
    assert len(result.content.encode("utf-8")) <= 64 * 1024
    assert result.content.endswith("\n[truncated]")


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["ripgrep", "python"])
@pytest.mark.parametrize("include_sensitive", [False, True])
async def test_directory_search_omits_sensitive_matches(
    tmp_path, monkeypatch, backend, include_sensitive
):
    if backend == "python":
        monkeypatch.setattr(shutil, "which", lambda _: None)
    elif not shutil.which("rg"):
        pytest.skip("ripgrep is unavailable")
    for name in [
        ".ENV.local",
        "test.pem",
        "credentials.json",
        ".aws/extra.txt",
        "code.txt",
    ]:
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(f"needle from {name}", encoding="utf-8")

    result = await search_text(
        Workspace(tmp_path),
        SearchTextInput(pattern="needle"),
        include_sensitive=include_sensitive,
    )

    assert not result.is_error
    assert result.content == "code.txt:1:needle from code.txt"
