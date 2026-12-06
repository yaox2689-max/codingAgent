import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from textwrap import dedent

import pytest
from fakes import FakeIO

from coding_agent.agent import ToolCall
from coding_agent.permissions import PermissionPolicy
from coding_agent.tools import LocalTools, RunCommandInput
from coding_agent.tools.command import run_command
from coding_agent.workspace import Workspace

pytestmark = pytest.mark.skipif(
    os.name != "nt", reason="Windows shell and process-tree tests"
)


def _python_command(tmp_path: Path, script: str) -> str:
    path = tmp_path / "test script.py"
    path.write_text(dedent(script), encoding="utf-8")
    return subprocess.list2cmdline([sys.executable, "-u", str(path)])


def _is_running(pid: int) -> bool:
    listing = subprocess.check_output(
        ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], timeout=5
    )
    return f'"{pid}"'.encode() in listing


@pytest.mark.asyncio
async def test_command_streams_interleaved_stdout_stderr_and_reports_exit_code(
    tmp_path,
):
    command = _python_command(
        tmp_path,
        """
        import sys
        import time
        from pathlib import Path

        for number, stream in enumerate([sys.stdout, sys.stderr, sys.stdout]):
            print(f"event-{number}", file=stream, flush=True)
            while not Path(f"ack-{number}").exists():
                time.sleep(0.02)
        sys.exit(7)
    """,
    )
    chunks = []

    async def on_output(chunk: str) -> None:
        chunks.append(chunk)
        for number in range(3):
            if f"event-{number}" in "".join(chunks):
                (tmp_path / f"ack-{number}").touch()

    result = await run_command(
        Workspace(tmp_path),
        RunCommandInput(command=command, purpose="inspect", timeout_seconds=8),
        on_output,
    )

    assert result.is_error and "exit code: 7" in result.content.lower()
    for output in ("".join(chunks), result.content):
        assert (
            output.index("event-0") < output.index("event-1") < output.index("event-2")
        )


@pytest.mark.asyncio
async def test_command_runs_in_requested_workspace_cwd(tmp_path):
    folder = tmp_path / "sub folder"
    folder.mkdir()
    command = _python_command(
        tmp_path,
        """
        from pathlib import Path
        Path("marker.txt").write_text("from child")
    """,
    )
    result = await run_command(
        Workspace(tmp_path),
        RunCommandInput(command=command, cwd="sub folder", purpose="verify"),
    )

    assert not result.is_error
    assert result.verification_command == command
    assert result.workspace_may_have_changed
    assert (folder / "marker.txt").read_text() == "from child"
    assert not (tmp_path / "marker.txt").exists()


@pytest.mark.asyncio
async def test_command_bounds_multibyte_model_output_and_streams_the_middle(tmp_path):
    command = _python_command(
        tmp_path,
        """
        import sys
        sys.stdout.buffer.write(('head:' + 'é' * 16_000 + 'middle:' + 'é' * 16_000 + ':tail').encode())
    """,
    )
    chunks = []

    async def on_output(chunk: str) -> None:
        chunks.append(chunk)

    result = await run_command(
        Workspace(tmp_path),
        RunCommandInput(command=command, purpose="inspect"),
        on_output,
    )

    assert not result.is_error
    assert result.verification_command is None
    assert len(result.content.encode()) <= 40 * 1024
    assert "head:" in result.content and ":tail" in result.content
    assert "truncated" in result.content.lower()
    assert "middle:" not in result.content
    assert (
        "".join(chunks) == "head:" + "é" * 16_000 + "middle:" + "é" * 16_000 + ":tail"
    )


@pytest.mark.asyncio
async def test_each_command_call_requires_approval(tmp_path):
    command = _python_command(tmp_path, "print('approved exactly once')")
    call = ToolCall(
        "1", "run_command", json.dumps({"command": command, "purpose": "inspect"})
    )
    io = FakeIO()
    tools = LocalTools(Workspace(tmp_path), PermissionPolicy(), io)

    first = await tools.execute(call)
    io.approved = False
    second = await tools.execute(call)

    assert not first.is_error and "approved exactly once" in first.content
    assert second.is_error and "approved exactly once" not in second.content
    assert len(io.approval_requests) == 2
    assert all(not request.can_remember for request in io.approval_requests)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stop", ["timeout", "event", "task", "orphan", "cleanup", "stalled_taskkill"]
)
async def test_stopping_command_reaps_parent_and_child(tmp_path, stop, monkeypatch):
    command = _python_command(
        tmp_path,
        f"""
        import os
        import subprocess
        import sys
        import time
        from pathlib import Path

        child = subprocess.Popen(
            [sys.executable, '-c', 'import time; time.sleep(20)'],
            stdout=sys.stdout, stderr=sys.stderr,
        )
        Path('pids').write_text(f'{{os.getpid()}} {{child.pid}}')
        print('tree ready', flush=True)
        if {stop != "orphan"}:
            time.sleep(20)
    """,
    )
    workspace = Workspace(tmp_path)
    ready = asyncio.Event()
    cancel = asyncio.Event()
    cleanup_started = asyncio.Event()
    release_cleanup = asyncio.Event()
    taskkill_killed = asyncio.Event()
    pid_file = tmp_path / "pids"

    if stop == "cleanup":
        spawn = asyncio.create_subprocess_exec

        async def delay_taskkill(executable, *args, **kwargs):
            if Path(executable).name.casefold() == "taskkill.exe":
                cleanup_started.set()
                await release_cleanup.wait()
            return await spawn(executable, *args, **kwargs)

        monkeypatch.setattr(asyncio, "create_subprocess_exec", delay_taskkill)
    elif stop == "stalled_taskkill":
        spawn = asyncio.create_subprocess_exec

        class StalledTaskkill:
            returncode = None

            async def wait(self) -> int:
                await release_cleanup.wait()
                return 0

            def kill(self) -> None:
                taskkill_killed.set()

        async def stall_taskkill(executable, *args, **kwargs):
            if Path(executable).name.casefold() == "taskkill.exe":
                return StalledTaskkill()
            return await spawn(executable, *args, **kwargs)

        monkeypatch.setattr(asyncio, "create_subprocess_exec", stall_taskkill)

    async def on_output(chunk: str) -> None:
        if "tree ready" in chunk:
            ready.set()

    runner = asyncio.create_task(
        run_command(
            workspace,
            RunCommandInput(
                command=command,
                purpose="verify",
                timeout_seconds=3 if stop in {"timeout", "orphan"} else 12,
            ),
            on_output,
            cancel,
        )
    )
    try:
        await asyncio.wait_for(ready.wait(), timeout=6)
        if stop in {"event", "cleanup", "stalled_taskkill"}:
            cancel.set()
        if stop == "cleanup":
            await asyncio.wait_for(cleanup_started.wait(), timeout=3)
            for _ in range(2):
                runner.cancel()
                await asyncio.sleep(0)
            assert not runner.done(), "Caller cancellation interrupted process cleanup"
            release_cleanup.set()
        if stop == "task":
            runner.cancel()
        if stop == "stalled_taskkill":
            await asyncio.wait_for(taskkill_killed.wait(), timeout=5)

        finished, _ = await asyncio.wait(
            {runner}, timeout=4 if stop == "stalled_taskkill" else 8
        )
        assert runner in finished, "Command cleanup did not finish"
        if stop in {"task", "cleanup"}:
            with pytest.raises(asyncio.CancelledError):
                runner.result()
        else:
            result = runner.result()
            assert result.is_error and result.verification_command is None
            assert (
                "timed out" if stop in {"timeout", "orphan"} else "cancelled"
            ) in result.content.lower()
            assert "tree ready" in result.content
        for pid in map(int, pid_file.read_text().split()):
            assert not await asyncio.to_thread(_is_running, pid), (
                f"Command left process {pid} running"
            )
    finally:
        release_cleanup.set()
        if pid_file.exists():
            for pid in map(int, pid_file.read_text().split()):
                if await asyncio.to_thread(_is_running, pid):
                    await asyncio.to_thread(
                        subprocess.run,
                        ["taskkill", "/PID", str(pid), "/T", "/F"],
                        capture_output=True,
                        check=False,
                        timeout=5,
                    )
        if not runner.done():
            runner.cancel()
        await asyncio.gather(runner, return_exceptions=True)


@pytest.mark.asyncio
async def test_pre_cancelled_command_never_starts(tmp_path):
    command = _python_command(
        tmp_path, "from pathlib import Path; Path('started').touch()"
    )
    cancel = asyncio.Event()
    cancel.set()

    result = await run_command(
        Workspace(tmp_path),
        RunCommandInput(command=command, purpose="verify"),
        cancel_event=cancel,
    )

    assert result.is_error and "cancelled" in result.content.lower()
    assert not (tmp_path / "started").exists()
