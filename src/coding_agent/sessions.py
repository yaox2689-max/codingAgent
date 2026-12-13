"""Atomic, workspace-bound session records."""

import json
import math
import os
import re
import tempfile
import time
import uuid
from contextlib import contextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from .agent import AgentState
from .telemetry import RunMetrics, TokenUsage
from .workspace import Workspace

LIMIT = 32 * 1024 * 1024
_TRACE_LIMIT = 2 * 1024 * 1024
_EVENT_NAMES = {
    "model_started",
    "model_completed",
    "model_failed",
    "tool_started",
    "tool_completed",
    "turn_started",
    "turn_completed",
    "turn_failed",
    "compaction_completed",
    "check_started",
    "check_completed",
    "trace_rotated",
}


def safe_event(event):
    if event.get("event") not in _EVENT_NAMES:
        raise ValueError("Invalid trace event type.")
    safe = {"event": event["event"], "timestamp": datetime.now(UTC).isoformat()}
    for name in ("tool", "error_type", "status"):
        if name in event:
            value = event[name]
            if not isinstance(value, str) or not re.fullmatch(
                r"[A-Za-z0-9_-]{1,100}", value
            ):
                raise ValueError("Invalid trace identifier.")
            safe[name] = value
    if "model_call" in event:
        RunMetrics.from_dict({"model_calls": event["model_call"]})
        safe["model_call"] = event["model_call"]
    if "check" in event:
        if type(event["check"]) is not int or event["check"] < 1:
            raise ValueError("Invalid check number.")
        safe["check"] = event["check"]
    if "duration_seconds" in event:
        RunMetrics.from_dict({"model_seconds": event["duration_seconds"]})
        safe["duration_seconds"] = event["duration_seconds"]
    if "is_error" in event:
        if type(event["is_error"]) is not bool:
            raise ValueError("Invalid trace status.")
        safe["is_error"] = event["is_error"]
    if "usage" in event:
        safe["usage"] = (
            asdict(TokenUsage(**event["usage"])) if event["usage"] is not None else None
        )
    return safe


class SessionError(RuntimeError):
    pass


def atomic_write(path: Path, data: bytes, mode: int | None = None):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        if mode is not None:
            temp.chmod(mode)
        os.replace(temp, path)
        sync_directory(path.parent)
    finally:
        temp.unlink(missing_ok=True)


def sync_directory(directory: Path):
    if os.name != "nt":
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def validate_messages(messages):
    if not isinstance(messages, list):
        raise TypeError("Invalid messages")
    pending = set()
    for message in messages:
        if not isinstance(message, dict):
            raise TypeError("Invalid message")
        role = message.get("role")
        calls = message.get("tool_calls", [])
        if role not in ("assistant", "tool", "user", "system") or not isinstance(
            calls, list
        ):
            raise ValueError("Invalid message role or tool calls")
        if not isinstance(message.get("content"), str) and not (
            role == "assistant" and calls and message.get("content") is None
        ):
            raise ValueError("Invalid message content")
        if role == "tool":
            call_id = message.get("tool_call_id")
            if not isinstance(call_id, str) or call_id not in pending:
                raise ValueError("Unmatched tool result")
            pending.remove(call_id)
        elif pending:
            raise ValueError("Missing tool results before next message")
        if calls and role != "assistant":
            raise ValueError("Unexpected tool calls")
        for call in calls:
            if not isinstance(call, dict) or call.get("type") != "function":
                raise ValueError("Invalid tool call")
            fn = call.get("function")
            key = call.get("id")
            if (
                not isinstance(key, str)
                or not key
                or key in pending
                or not isinstance(fn, dict)
            ):
                raise ValueError("Invalid tool identifier")
            if (
                not isinstance(fn.get("name"), str)
                or not fn["name"]
                or not isinstance(fn.get("arguments"), str)
            ):
                raise ValueError("Invalid tool function")
            pending.add(key)
    # A final unfinished batch is valid durable progress. Resume repairs the missing results.


class SessionStore:
    def __init__(self, workspace: Workspace):
        self.root = workspace.root
        self.directory = self.root / ".coding-agent" / "state"
        self._directory().mkdir(parents=True, exist_ok=True)
        self._ensure_ignored()

    def _ensure_ignored(self):
        ignore = self._directory() / ".gitignore"
        try:
            with ignore.open("xb") as stream:
                stream.write(b"*\n")
                stream.flush()
                os.fsync(stream.fileno())
            sync_directory(ignore.parent)
        except FileExistsError:
            if (
                ignore.is_symlink()
                or ignore.is_junction()
                or not ignore.is_file()
                or ignore.stat().st_nlink != 1
            ):
                raise SessionError("Unsafe state .gitignore file.") from None
            with ignore.open("rb") as stream:
                contents = stream.read(8193)
            rules = [
                line
                for line in contents.splitlines()
                if line and not line.startswith(b"#")
            ]
            if len(contents) > 8192 or not rules or rules[-1] != b"*":
                raise SessionError(
                    "Existing state .gitignore must end with a wildcard rule."
                ) from None
        except OSError as exc:
            raise SessionError(f"Cannot protect session storage: {exc}") from exc

    def _directory(self):
        for path in (self.directory.parent, self.directory):
            if path.is_symlink() or path.is_junction():
                raise SessionError("Unsafe session storage directory.")
        return self.directory

    def _path(self, key, suffix):
        if not re.fullmatch("[0-9a-f]{32}", key):
            raise SessionError("Invalid session ID.")
        path = self._directory() / (key + suffix)
        if (
            path.is_symlink()
            or path.is_junction()
            or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1))
        ):
            raise SessionError("Unsafe session storage file.")
        return path

    def read_record(self, key, suffix):
        try:
            with self._path(key, suffix).open("rb") as stream:
                data = stream.read(LIMIT + 1)
            if len(data) > LIMIT:
                raise SessionError("Session record exceeds size limit.")
            row = json.loads(data)
            if type(row["version"]) is not int or (
                row["version"],
                row["workspace"],
                row["id"],
            ) != (
                1,
                str(self.root),
                key,
            ):
                raise SessionError("Invalid session version or workspace.")
            if suffix == ".json" and (
                not isinstance(row.get("model"), str)
                or not row["model"]
                or type(row.get("updated")) not in (int, float)
                or not math.isfinite(row["updated"])
                or row["updated"] < 0
            ):
                raise SessionError(f"Invalid metadata for session {key}.")
            if suffix == ".json" and (
                not isinstance(row.get("provider", "deepseek"), str)
                or not row.get("provider", "deepseek")
                or (
                    row.get("base_url") is not None
                    and not isinstance(row["base_url"], str)
                )
            ):
                raise SessionError(f"Invalid model configuration for session {key}.")
            return row
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            RecursionError,
            OverflowError,
        ) as exc:
            raise SessionError(f"Cannot read session {key}: {exc}") from exc

    def write_record(self, key, suffix, payload):
        row = dict(payload, version=1, workspace=str(self.root), id=key)
        data = json.dumps(row, ensure_ascii=True).encode()
        if len(data) > LIMIT:
            raise SessionError("Session record exceeds size limit.")
        try:
            atomic_write(self._path(key, suffix), data)
        except OSError as exc:
            raise SessionError(str(exc)) from exc

    def create(self, model, *, provider="deepseek", base_url=None):
        key = uuid.uuid4().hex
        self.save(key, AgentState([]), model, provider=provider, base_url=base_url)
        return key

    def save(self, session_id, state, model, *, provider="deepseek", base_url=None):
        payload = asdict(state)
        payload["changed_files"] = sorted(state.changed_files)
        self.write_record(
            session_id,
            ".json",
            {
                "state": payload,
                "model": model,
                "provider": provider,
                "base_url": base_url,
                "updated": time.time(),
            },
        )

    def model_config(self, session_id):
        row = self.read_record(session_id, ".json")
        return {
            "provider": row.get("provider", "deepseek"),
            "model": row["model"],
            "base_url": row.get("base_url"),
        }

    def load(self, session_id):
        row = self.read_record(session_id, ".json")
        try:
            state = row["state"]
            state["metrics"] = RunMetrics.from_dict(state.get("metrics", {}))
            validate_messages(state["messages"])
            if not isinstance(state["changed_files"], list) or not all(
                isinstance(p, str) for p in state["changed_files"]
            ):
                raise ValueError("Invalid file list")
            if (
                not isinstance(row["model"], str)
                or type(state["workspace_dirty"]) is not bool
            ):
                raise ValueError("Invalid state")
            state["changed_files"] = set(state["changed_files"])
            if state["last_call"] is not None:
                call = state["last_call"]
                if (
                    not isinstance(call, list)
                    or len(call) != 2
                    or not all(isinstance(x, str) for x in call)
                ):
                    raise ValueError("Invalid previous tool call")
                state["last_call"] = tuple(call)
            for name in ("verification_reminders", "consecutive_calls"):
                if type(state[name]) is not int or state[name] < 0:
                    raise ValueError(f"Invalid {name}")
            if state["verification_command"] is not None and not isinstance(
                state["verification_command"], str
            ):
                raise ValueError("Invalid verification command")
            return AgentState(**state), row["model"]
        except (KeyError, ValueError, TypeError) as exc:
            raise SessionError(f"Invalid session state: {exc}") from exc

    def list_sessions(self):
        result = []
        for path in self._directory().glob("*.json"):
            row = self.read_record(path.stem, ".json")
            result.append({field: row[field] for field in ("id", "model", "updated")})
        return sorted(result, key=lambda item: item["updated"], reverse=True)

    def append_event(self, session_id, event):
        try:
            line = (json.dumps(safe_event(event), ensure_ascii=False) + "\n").encode(
                "utf-8"
            )
            path = self._path(session_id, ".events.jsonl")
            existing = b""
            if path.exists():
                with path.open("rb") as stream:
                    existing = stream.read(_TRACE_LIMIT + 1)
                if len(existing) > _TRACE_LIMIT:
                    raise ValueError("Trace exceeds its size limit.")
                if existing and not existing.endswith(b"\n"):
                    boundary = existing.rfind(b"\n")
                    existing = existing[: boundary + 1]
            contents = existing + line
            if len(contents) > _TRACE_LIMIT:
                marker = b'{"event":"trace_rotated"}\n'
                tail = contents[-(_TRACE_LIMIT - len(marker)) :]
                contents = marker + tail.partition(b"\n")[2]
            atomic_write(path, contents)
        except (OSError, ValueError, TypeError) as exc:
            raise SessionError(
                f"Cannot write session trace ({type(exc).__name__})."
            ) from exc

    def read_events(self, session_id, *, limit=50):
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise SessionError("Trace limit must be between 1 and 1000.")
        path = self._path(session_id, ".events.jsonl")
        if not path.exists():
            return {"events": [], "partial": False, "rotated": False}
        try:
            with path.open("rb") as stream:
                data = stream.read(_TRACE_LIMIT + 1)
            if len(data) > _TRACE_LIMIT:
                raise ValueError("Trace exceeds its size limit.")
            partial = bool(data) and not data.endswith(b"\n")
            lines = data.splitlines()
            if partial:
                lines.pop()
            events = [json.loads(line) for line in lines if line]
            if not all(
                isinstance(event, dict) and event.get("event") in _EVENT_NAMES
                for event in events
            ):
                raise ValueError("Invalid trace record.")
            return {
                "events": events[-limit:],
                "partial": partial,
                "rotated": bool(events) and events[0]["event"] == "trace_rotated",
            }
        except (OSError, ValueError) as exc:
            raise SessionError(
                f"Cannot read session trace ({type(exc).__name__})."
            ) from exc

    def latest(self):
        rows = self.list_sessions()
        if not rows:
            raise SessionError("No saved sessions.")
        return rows[0]["id"]

    @contextmanager
    def lock(self, session_id):
        with self._path(session_id, ".lock").open("a+b") as stream:
            try:
                if os.name == "nt":
                    import msvcrt

                    stream.seek(0)
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise SessionError("Session is already open.") from exc
            yield
