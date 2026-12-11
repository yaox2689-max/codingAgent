# Persistent and extensible agent implementation plan

> **For agentic workers:** Use executing-plans for integration and task-specific delegated implementation plus requesting-code-review for review. Track completion below.

**Goal** Complete the requested local session, project policy, checkpoint and extension capabilities.

**Architecture** Extend the existing CodingAgent loop with optional persistence and context management. Keep policies and extensions in focused modules, assembled by the CLI.

**Tech Stack** Python 3.12, asyncio, Pydantic, SQLite or atomic JSON, pytest, Ruff, ty.

**Spec** `docs/superpowers/specs/2026-12-09-agent-capabilities-design.md`

## Global constraints

- Keep existing run/review entry points and exact edit/hash behavior.
- Offline tests only, preserve Windows command cleanup.
- Model tools cannot read/write `.coding-agent/state/` or Git metadata.
- Permissions and pending verification survive every relevant runtime path.

## Review focus

- Crash between tool side effect and persistence must remain recoverable.
- Tool-call/result groups must stay valid after resume and compaction.
- Deny rules and sensitive path approvals must also apply in extensions.
- Checkpoint restore must preserve later user edits and validate every target first.
- Timeout and cancellation must clean up extension processes and persist dirty state.

## Task 1 — Project context and configuration

- [x] Add `configuration.py` and tests for TOML settings, root/nested instructions and skill discovery.
- [x] Extend permission rules and local tools with config deny/ask/allow precedence and nested instruction evidence.
- [x] Verify focused tests and existing permission tests.

## Task 2 — Session storage and checkpoints

- [x] Add `sessions.py` and tests for atomic save/load/list, lock ownership, data validation and workspace binding.
- [x] Add `checkpoints.py` and tests for persistent before/after snapshots, conflicts, new files, multi-file preflight and restoration.
- [x] Exclude local state from Git and model tool access.

## Task 3 — Context management and durable loop

- [x] Add test-first persistence callbacks at message/tool boundaries and interrupted tool-result repair.
- [x] Add manual/automatic provider compaction retaining recent complete turns and verification state.
- [x] Ensure failure leaves valid saved messages and conservative verification state.

## Task 4 — Extensions

- [x] Implement settings-driven Skills and Hooks with actual bounded command execution and approval.
- [x] Implement a bounded MCP stdio tool client with local server protocol tests.
- [x] Implement read-only isolated subagent tool with permission and context tests.

## Task 5 — CLI and delivery

- [x] Assemble all features through run/chat and retain immutable review behavior.
- [x] Add sessions, resume, compact, skill, checkpoint and rewind CLI flows.
- [x] Document exact configuration and limitations with runnable examples.
- [x] Run focused and full offline verification, inspect packaging, obtain independent review and fix findings.

## Verification and decisions

Atomic JSON records store the versioned session and checkpoint data. Each target
workspace gets a self-ignoring state directory. Permission restrictions also filter
review diffs, including renamed paths and filenames interpreted literally by Git.
Manual skill dispatch persists a pending tool call before running hooks. File edits
sync staged bytes, recheck source after journal creation, and sync the replacement
before finalizing its checkpoint.

Final offline suite passed with 233 tests and 1 opt-in live API test skipped. Ruff,
ty and diff whitespace checks passed. Built wheel imports all six feature modules.
Source and wheel archives exclude private state and caches. The installed CLI smoke
check created a session, listed it and resumed it in a separate process.

Independent storage, extension and integration reviews were completed. Their
important findings were fixed and covered by focused regressions before the final
suite. No commit, push or remote service connection was performed.
