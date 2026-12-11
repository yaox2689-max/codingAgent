"""Durable, per-turn snapshots of local text edits."""

import base64
import os
import stat
import uuid
from pathlib import Path

from .sessions import SessionError, SessionStore, atomic_write, sync_directory
from .workspace import Workspace

MAX_FILE = 1024 * 1024


class CheckpointError(RuntimeError):
    pass


def encode_text(data):
    if len(data) > MAX_FILE or b"\0" in data:
        raise CheckpointError("Checkpoint requires a bounded text file.")
    try:
        data.decode("utf-8")
    except UnicodeError as exc:
        raise CheckpointError("Checkpoint requires UTF-8 text.") from exc
    return base64.b64encode(data).decode()


def decode_text(encoded):
    data = base64.b64decode(encoded, validate=True)
    if encode_text(data) != encoded:
        raise ValueError("Invalid checkpoint bytes.")
    return data


class CheckpointManager:
    def __init__(self, store: SessionStore, session_id: str, workspace: Workspace):
        self.store = store
        self.session_id = session_id
        self.workspace = workspace
        self.turn = None
        self.task = ""

    def _read(self):
        try:
            if not self.store._path(self.session_id, ".checkpoints").exists():
                return [], None
            row = self.store.read_record(self.session_id, ".checkpoints")
            history = row["history"]
            if not isinstance(history, list):
                raise TypeError
            ids = set()
            for turn in history:
                key = turn["id"]
                if (
                    not isinstance(key, str)
                    or uuid.UUID(hex=key).hex != key
                    or key in ids
                ):
                    raise ValueError
                ids.add(key)
                if not isinstance(turn["task"], str) or not isinstance(
                    turn["files"], dict
                ):
                    raise TypeError
                for path, record in turn["files"].items():
                    candidate = Path(path)
                    parts = [part.casefold() for part in candidate.parts]
                    if (
                        not path
                        or not candidate.parts
                        or candidate.anchor
                        or ".." in parts
                        or candidate.as_posix() != path
                        or ".git" in parts
                        or any(p.endswith((" ", ".")) or ":" in p for p in parts)
                        or any(
                            parts[i : i + 2] == [".coding-agent", "state"]
                            for i in range(len(parts))
                        )
                        or not isinstance(record, dict)
                        or "before" not in record
                    ):
                        raise ValueError
                    if ("pending" in record) == ("after" in record):
                        raise ValueError
                    if set(record) - {"before", "after", "pending", "expected"}:
                        raise ValueError
                    for field, snap in record.items():
                        if field == "expected":
                            if "pending" not in record:
                                raise ValueError
                            decode_text(snap)
                        elif snap is not None:
                            if not isinstance(snap, dict) or set(snap) != {
                                "data",
                                "mode",
                            }:
                                raise ValueError
                            if (
                                type(snap["mode"]) is not int
                                or not 0 <= snap["mode"] <= 0o7777
                            ):
                                raise ValueError
                            decode_text(snap["data"])
            transaction = row.get("transaction")
            if transaction is not None and (
                not isinstance(transaction, dict)
                or transaction["id"] not in ids
                or transaction["direction"] not in ("forward", "back")
            ):
                raise ValueError
            return history, transaction
        except (KeyError, ValueError, AttributeError, TypeError, SessionError) as exc:
            raise CheckpointError("Invalid checkpoint journal.") from exc

    def _history(self):
        history, transaction = self._read()
        if transaction is not None:
            raise CheckpointError("Interrupted rewind requires recovery.")
        return history

    def _save(self, history, transaction=None):
        try:
            self.store.write_record(
                self.session_id,
                ".checkpoints",
                {"history": history, "transaction": transaction},
            )
        except SessionError as exc:
            raise CheckpointError(str(exc)) from exc

    def begin_turn(self, task):
        self.turn = uuid.uuid4().hex
        self.task = task

    def _path(self, relative):
        try:
            resolved = self.workspace.resolve(relative, for_write=True)
            path = self.workspace.root
            for part in Path(relative).parts:
                path /= part
                if path.is_symlink() or path.is_junction():
                    raise CheckpointError("Cannot checkpoint linked paths.")
            if path.exists() and (not path.is_file() or path.stat().st_nlink != 1):
                raise CheckpointError("Checkpoint requires an ordinary file.")
            return resolved
        except (ValueError, OSError) as exc:
            raise CheckpointError(str(exc)) from exc

    def _snapshot(self, relative):
        path = self._path(relative)
        if not path.exists():
            return None
        with path.open("rb") as stream:
            data = stream.read(MAX_FILE + 1)
            mode = stat.S_IMODE(os.fstat(stream.fileno()).st_mode)
        return {"data": encode_text(data), "mode": mode}

    def before_edit(self, relative_path, expected_after: bytes | None = None):
        if self.turn is None:
            raise CheckpointError("Begin a turn before editing.")
        path = self._path(relative_path).relative_to(self.workspace.root).as_posix()
        before = self._snapshot(path)
        history = self._history()
        if not history or history[-1]["id"] != self.turn:
            history.append({"id": self.turn, "task": self.task, "files": {}})
        files = history[-1]["files"]
        if (
            path in files
            and files[path].get("after", files[path].get("pending")) != before
        ):
            raise CheckpointError(f"File changed outside agent edit: {path}")
        if path not in files:
            files[path] = {"before": before}
        if expected_after is not None:
            files[path]["expected"] = encode_text(expected_after)
        files[path]["pending"] = before
        files[path].pop("after", None)
        self._save(history)

    def cancel_edit(self, relative_path: str) -> None:
        """Discard an unapplied edit intent without observing the current file."""
        history = self._history()
        if not history or history[-1]["id"] != self.turn:
            raise CheckpointError("No edit pending for this turn.")
        files = history[-1]["files"]
        name = next((name for name in files if Path(name) == Path(relative_path)), None)
        if name is None or "pending" not in files[name]:
            raise CheckpointError("No edit pending for this path.")
        record = files[name]
        self._settle(record, record["pending"])
        if record["after"] == record["before"]:
            del files[name]
            if not files:
                history.pop()
        self._save(history)

    def after_edit(self, relative_path):
        path = self._path(relative_path).relative_to(self.workspace.root).as_posix()
        history = self._history()
        record = history[-1]["files"][path]
        self._settle(record, self._snapshot(path), live=True)
        self._save(history)

    def list_checkpoints(self):
        return [
            {"id": row["id"], "task": row["task"], "files": list(row["files"])}
            for row in reversed(self._history())
        ]

    def _restore(self, name, snapshot):
        path = self._path(name)
        if snapshot is None:
            path.unlink(missing_ok=True)
            sync_directory(path.parent)
        else:
            atomic_write(
                path,
                base64.b64decode(snapshot["data"], validate=True),
                snapshot["mode"],
            )

    def _settle(self, record, current, *, live=False):
        previous = record["pending"]
        if current != previous:
            if "expected" in record:
                if current is None or current["data"] != record["expected"]:
                    raise CheckpointError("Pending edit conflicts with current file.")
            elif not live:
                raise CheckpointError("Pending edit has unknown current contents.")
        record["after"] = current
        record.pop("pending")
        record.pop("expected", None)

    def _plan(self, history, checkpoint_id):
        index = next(
            (i for i, row in enumerate(history) if row["id"] == checkpoint_id), None
        )
        if index is None:
            raise CheckpointError("Unknown checkpoint.")
        originals = {}
        targets = {}
        for row in reversed(history[index:]):
            for path, record in row["files"].items():
                if "after" not in record:
                    raise CheckpointError("Unresolved pending edit.")
                if path not in originals:
                    originals[path] = record["after"]
                    targets[path] = originals[path]
                if targets[path] != record["after"]:
                    raise CheckpointError(f"Checkpoint conflict: {path}")
                targets[path] = record["before"]
        return index, originals, targets

    def _apply_transaction(self, history, transaction):
        index, originals, targets = self._plan(history, transaction["id"])
        forward = transaction["direction"] == "forward"
        destination = targets if forward else originals
        for path in destination:
            if self._snapshot(path) not in (originals[path], targets[path]):
                raise CheckpointError(f"Checkpoint conflict: {path}")
        for path, snapshot in destination.items():
            current = self._snapshot(path)
            if current not in (originals[path], targets[path]):
                raise CheckpointError(f"Checkpoint conflict: {path}")
            if current != snapshot:
                self._restore(path, snapshot)
        self._save(history[:index] if forward else history)
        return tuple(destination)

    def recover(self):
        history, transaction = self._read()
        if transaction is not None:
            return self._apply_transaction(history, transaction)
        pending = []
        for row in history:
            for path, record in row["files"].items():
                if "pending" in record:
                    self._settle(record, self._snapshot(path))
                    pending.append(path)
        if pending:
            self._save(history)
        return tuple(pending)

    def rewind(self, checkpoint_id):
        self.recover()
        history = self._history()
        _, originals, _ = self._plan(history, checkpoint_id)
        for path, snapshot in originals.items():
            if self._snapshot(path) != snapshot:
                raise CheckpointError(f"Checkpoint conflict: {path}")
        transaction = {"id": checkpoint_id, "direction": "forward"}
        self._save(history, transaction)
        try:
            paths = self._apply_transaction(history, transaction)
        except Exception as exc:
            transaction["direction"] = "back"
            self._save(history, transaction)
            self._apply_transaction(history, transaction)
            raise CheckpointError(f"Rewind failed: {exc}") from exc
        self.turn = None
        return paths
