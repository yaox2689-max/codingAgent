from __future__ import annotations

import asyncio
import codecs
import os
import subprocess
import time
from collections.abc import Awaitable, Callable
from contextlib import ExitStack
from pathlib import Path

from coding_agent.agent import ToolResult
from coding_agent.tools import RunCommandInput
from coding_agent.tools._windows import CREATE_SUSPENDED, WindowsJob
from coding_agent.workspace import Workspace

_OUTPUT_LIMIT = 40 * 1024
_TRUNCATED = b"\n[output truncated]\n"
_TASKKILL_TIMEOUT = 2
type OutputHandler = Callable[[str], Awaitable[None]]


async def run_command(
    workspace: Workspace,
    input: RunCommandInput,
    on_output: OutputHandler | None = None,
    cancel_event: asyncio.Event | None = None,
    *,
    stdin_text: str | None = None,
) -> ToolResult:
    if cancel_event is not None and cancel_event.is_set():
        return ToolResult("Command cancelled before launch.", is_error=True)

    try:
        cwd = workspace.resolve(input.cwd)
        if not cwd.is_dir():
            return ToolResult(
                "Expected a workspace directory for command cwd.", is_error=True
            )
        with ExitStack() as stack:
            job = stack.enter_context(WindowsJob()) if os.name == "nt" else None
            return await _execute(
                cwd, input, on_output, cancel_event, job, stdin_text=stdin_text
            )
    except (OSError, ValueError) as exc:
        return ToolResult(f"Command error: {str(exc)[:1024]}", is_error=True)


async def _launch_shell(
    command: str, cwd: Path, job: WindowsJob | None, pipe_stdin: bool = False
) -> asyncio.subprocess.Process:
    process = await asyncio.create_subprocess_shell(
        command,
        cwd=cwd,
        stdin=asyncio.subprocess.PIPE if pipe_stdin else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        creationflags=(subprocess.CREATE_NEW_PROCESS_GROUP | CREATE_SUSPENDED)
        if os.name == "nt"
        else 0,
    )
    if job is not None:
        try:
            job.start(process.pid)
        except OSError:
            if process.returncode is None:
                process.kill()
            await process.communicate()
            raise
    return process


async def _execute(
    cwd: Path,
    input: RunCommandInput,
    on_output: OutputHandler | None,
    cancel_event: asyncio.Event | None,
    job: WindowsJob | None,
    *,
    stdin_text: str | None = None,
) -> ToolResult:
    start = time.monotonic()
    launching = asyncio.create_task(
        _launch_shell(input.command, cwd, job, True)
        if stdin_text is not None
        else _launch_shell(input.command, cwd, job)
    )
    try:
        process = await asyncio.shield(launching)
    except asyncio.CancelledError:
        # Keep the process handle when cancellation happens during launch.
        await _wait_for_cleanup(asyncio.create_task(_cancel_launch(launching, job)))
        raise

    assert process.stdout is not None and process.stderr is not None
    capture = _OutputCapture()
    readers = (
        asyncio.create_task(_stream(process.stdout, capture, on_output)),
        asyncio.create_task(_stream(process.stderr, capture, on_output)),
    )
    if stdin_text is not None:
        readers += (asyncio.create_task(_write_stdin(process, stdin_text)),)
    completion = asyncio.gather(process.wait(), *readers)
    cancelled = (
        asyncio.create_task(cancel_event.wait()) if cancel_event is not None else None
    )
    pending = {completion} if cancelled is None else {completion, cancelled}
    finished = False
    reason = None
    try:
        ready, _ = await asyncio.wait(
            pending, timeout=input.timeout_seconds, return_when=asyncio.FIRST_COMPLETED
        )
        if completion in ready:
            await completion
            finished = True
        else:
            reason = "Command cancelled." if ready else "Command timed out."
    finally:
        if cancelled is not None:
            cancelled.cancel()
        if not finished:
            await _wait_for_cleanup(
                asyncio.create_task(_cleanup_process(process, job, readers, completion))
            )

    header = (
        f"Exit code: {process.returncode}\n"
        f"Elapsed: {time.monotonic() - start:.2f}s\n"
        f"Timed out: {str(reason == 'Command timed out.').lower()}\n"
    )
    if reason is not None:
        header += f"{reason}\n"
    success = finished and process.returncode == 0
    return ToolResult(
        header + capture.render(_OUTPUT_LIMIT - len(header.encode())),
        is_error=not success,
        verification_command=input.command
        if success and input.purpose == "verify"
        else None,
        workspace_may_have_changed=True,
    )


async def _write_stdin(process: asyncio.subprocess.Process, text: str) -> None:
    assert process.stdin is not None
    try:
        process.stdin.write(text.encode("utf-8"))
        await process.stdin.drain()
    except (BrokenPipeError, ConnectionResetError):
        pass
    finally:
        process.stdin.close()


async def _stream(
    reader: asyncio.StreamReader,
    capture: _OutputCapture,
    on_output: OutputHandler | None,
) -> None:
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    while True:
        chunk = await reader.read(4096)
        text = decoder.decode(chunk, final=not chunk)
        if text:
            capture.append(text)
            if on_output is not None:
                await on_output(text)
        if not chunk:
            return


async def _wait_for_cleanup(cleanup: asyncio.Task[None]) -> None:
    # Keep the job context alive even if the caller is cancelled repeatedly.
    cancellation = None
    while not cleanup.done():
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError as exc:
            cancellation = exc
    cleanup.result()
    if cancellation is not None:
        raise cancellation


async def _cancel_launch(
    launching: asyncio.Task[asyncio.subprocess.Process], job: WindowsJob | None
) -> None:
    try:
        process = await launching
    except (OSError, ValueError):
        return
    await _cleanup_process(process, job)


async def _cleanup_process(
    process: asyncio.subprocess.Process,
    job: WindowsJob | None,
    readers: tuple[asyncio.Task[None], ...] = (),
    completion: Awaitable[object] | None = None,
) -> None:
    try:
        await _terminate_tree(process, job)
    except OSError:
        if job is not None:
            job.close()
        raise
    finally:
        for reader in readers:
            reader.cancel()
        await asyncio.gather(*readers, return_exceptions=True)
        # Drain the pipes even if the output handler was interrupted.
        await process.communicate()
        if completion is not None:
            await asyncio.gather(completion, return_exceptions=True)


async def _terminate_tree(
    process: asyncio.subprocess.Process, job: WindowsJob | None
) -> None:
    if os.name == "nt" and process.returncode is None:
        taskkill = (
            Path(os.environ.get("SystemRoot", r"C:\Windows"))
            / "System32"
            / "taskkill.exe"
        )
        try:
            killer = await asyncio.create_subprocess_exec(
                str(taskkill),
                "/PID",
                str(process.pid),
                "/T",
                "/F",
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            try:
                await asyncio.wait_for(killer.wait(), timeout=_TASKKILL_TIMEOUT)
            except TimeoutError:
                # Asyncio tracks helper exit independently of job cleanup.
                if killer.returncode is None:
                    try:
                        killer.kill()
                    except ProcessLookupError:
                        pass
        except OSError:
            pass
    if job is not None:
        # The job retains descendants after a parent exits or taskkill misses one.
        await job.terminate_and_wait()
        return
    if process.returncode is None:
        try:
            process.kill()
        except ProcessLookupError:
            pass


class _OutputCapture:
    def __init__(self) -> None:
        self.head = bytearray()
        self.tail = bytearray()
        self.size = 0

    def append(self, text: str) -> None:
        chunk = text.encode()
        self.size += len(chunk)
        self.head.extend(chunk[: _OUTPUT_LIMIT - len(self.head)])
        self.tail.extend(chunk)
        del self.tail[: -(_OUTPUT_LIMIT // 2)]

    def render(self, budget: int) -> str:
        if self.size <= budget:
            return self.head.decode()
        available = budget - len(_TRUNCATED)
        head = available // 2
        tail = available - head
        return (
            self.head[:head].decode(errors="ignore")
            + _TRUNCATED.decode()
            + self.tail[-tail:].decode(errors="ignore")
        )
