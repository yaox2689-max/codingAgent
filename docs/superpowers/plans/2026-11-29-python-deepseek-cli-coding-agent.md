# Python + DeepSeek CLI Coding Agent Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a reliable, single-process Python CLI Coding Agent that uses DeepSeek to create projects, modify existing code, run commands and tests, self-correct, and review changes.

**Architecture:** A terminal adapter drives one explicit in-memory Agent Loop. The loop calls one DeepSeek Chat Completions client and delegates exactly five local tools through hard-coded permission checks. Filesystem and subprocess boundaries are deterministic and independently testable; no framework, provider registry, persistence, indexing, or plugin layer is introduced.

**Tech Stack:** Python 3.12+, uv, OpenAI Python SDK against DeepSeek, Pydantic, Rich, asyncio, pytest, pytest-asyncio, Ruff, ty.

**Spec:** `docs/superpowers/specs/2026-11-29-python-deepseek-cli-coding-agent-design.md`

## Global Constraints

- MVP support target is Windows 11.
- Runtime dependencies are limited to `openai`, `pydantic`, and `rich`.
- The production model implementation is only `DeepSeekClient`, defaulting to `deepseek-flash` at `https://api.deepseek.com`.
- Chat Completions uses `extra_body={"thinking": {"type": "disabled"}}` in the MVP.
- The only tools are `list_files`, `read_file`, `search_text`, `edit_file`, and `run_command`.
- Tool calls execute sequentially and the default loop limit is 30 model steps.
- Direct paths outside the workspace, symlink escapes, and direct `.git` edits are denied.
- `edit_file` uses unique exact replacement, SHA-256 stale-read protection, and atomic replacement.
- File writes and commands require approval unless `--auto` is active; `--auto` never bypasses deny decisions.
- A result cannot be reported as verified unless a successful `purpose="verify"` command occurred after the latest edit.
- No LangChain, LangGraph, PydanticAI, provider registry, database, repo index, MCP, ACP, plugins, multi-agent runtime, or event system.

## Review Focus

1. Malformed or hallucinated tool arguments must become model-visible tool errors rather than crash the process. Covered in Tasks 2 and 7.
2. `..`, absolute outside paths, and symlink/junction escapes must never reach file operations. Covered in Task 4.
3. Zero matches, multiple matches, and stale SHA-256 values must leave the target file byte-for-byte unchanged. Covered in Task 6.
4. Hanging commands, large output, and Ctrl+C must terminate the process tree and bound the model-visible result. Covered in Task 7.
5. A model that tries to finish after editing without verification must be reminded, then finish only as verified or explicitly unverified. Covered in Task 8.

---

## File Map

```text
pyproject.toml                         package metadata, dependencies, scripts, tools
README.md                              installation, safety boundary, usage
src/coding_agent/__init__.py          package version only
src/coding_agent/cli.py               argparse, TerminalIO, dependency assembly
src/coding_agent/agent.py             types, protocols, loop, in-memory state
src/coding_agent/deepseek.py          DeepSeek Chat Completions adapter and streaming
src/coding_agent/context.py           initial messages and output bounds
src/coding_agent/workspace.py         canonical workspace and path safety
src/coding_agent/permissions.py       hard-coded allow/ask/deny decisions
src/coding_agent/prompts.py           development and review prompts
src/coding_agent/tools/__init__.py    five Pydantic inputs and fixed dispatcher
src/coding_agent/tools/files.py       list/read/exact-edit operations
src/coding_agent/tools/search.py      ripgrep with Python fallback
src/coding_agent/tools/command.py     async subprocess, timeout, output cap, cancellation
tests/fakes.py                        FakeModel, FakeIO, scripted tool executor
tests/test_cli.py                     parser and terminal behavior
tests/test_agent.py                   loop, limits, verification behavior
tests/test_deepseek.py                request/response mapping and stream aggregation
tests/test_context.py                 initial summary and truncation
tests/test_workspace.py               traversal, symlink and .git boundaries
tests/test_files.py                   list/read/edit behavior
tests/test_search.py                  rg and fallback search behavior
tests/test_permissions.py             allow/ask/deny and --auto behavior
tests/test_command.py                 command output, timeout and cancellation
tests/test_review.py                  diff scope and edit-tool removal
tests/test_e2e.py                     three scripted product scenarios
```

### Task 1: Package Skeleton and CLI Contract

**Files:**
- Create: `pyproject.toml`
- Create: `README.md`
- Create: `src/coding_agent/__init__.py`
- Create: `src/coding_agent/cli.py`
- Create: `tests/test_cli.py`

**Interfaces:**
- Produces: `build_parser() -> argparse.ArgumentParser`
- Produces: `async_main(argv: Sequence[str] | None = None) -> int`
- Produces: `main() -> NoReturn`
- Produces CLI commands `coding-agent run [PROMPT]` and `coding-agent review [--staged | --base REF]`

- [ ] **Step 1: Initialize the repository and write the packaging test**

Create a Git repository if one does not exist. Add tests asserting that `build_parser()` accepts `run`, `review`, `--auto`, `--model`, `--max-steps`, `--staged`, and `--base`, and rejects simultaneous `--staged --base`.

- [ ] **Step 2: Run the test to verify it fails**

Run: `uv run pytest tests/test_cli.py -q`

Expected: FAIL because the package and parser do not exist.

- [ ] **Step 3: Add the minimal project files**

Set `requires-python = ">=3.12"`, runtime dependencies `openai`, `pydantic`, `rich`, development dependencies `pytest`, `pytest-asyncio`, `ruff`, and `ty`, and script `coding-agent = "coding_agent.cli:main"`. Implement the parser only; command execution may return a clear temporary nonzero code until Task 8.

- [ ] **Step 4: Verify packaging and parser behavior**

Run: `uv sync --all-groups`

Run: `uv run pytest tests/test_cli.py -q`

Run: `uv run ruff check .`

Expected: dependency sync succeeds, tests pass, Ruff reports no errors.

- [ ] **Step 5: Commit**

```bash
git add pyproject.toml README.md src/coding_agent tests/test_cli.py docs
git commit -m "chore: initialize Python coding agent"
```

### Task 2: Explicit Agent Loop with Test Fakes

**Files:**
- Create: `src/coding_agent/agent.py`
- Create: `tests/fakes.py`
- Create: `tests/test_agent.py`

**Interfaces:**
- Produces: `ToolCall(id: str, name: str, arguments_json: str)`
- Produces: `ToolResult(content: str, is_error: bool = False, changed_files: tuple[str, ...] = (), verification_command: str | None = None)`
- Produces: `AssistantTurn(message: dict[str, Any], text: str, tool_calls: tuple[ToolCall, ...])`
- Produces: `AgentResult(text: str, status: Literal["verified", "unverified", "failed"], changed_files: tuple[str, ...], verification_command: str | None)`
- Produces: `ChatModel.complete(messages: list[dict[str, Any]], tools: list[dict[str, Any]], on_text: Callable[[str], Awaitable[None]] | None = None) -> AssistantTurn`
- Produces: `AgentIO.write_text`, `show_tool_call`, `show_tool_result`, and `approve`
- Produces: `CodingAgent(model, io, tool_definitions, execute_tool, max_steps=30).run(task, system_prompt) -> AgentResult`

- [ ] **Step 1: Write failing loop tests**

Test these exact behaviors with `FakeModel` and a scripted async executor:

- a text-only response ends with `AgentResult.status == "verified"` when nothing changed;
- one tool call appends one matching `role="tool"` message before the next model call;
- two tool calls execute in response order;
- a raised tool exception becomes `ToolResult(is_error=True)` and is returned to the model;
- a malformed tool argument result does not crash the loop;
- the third consecutive identical name-plus-arguments call returns a repeated-call error;
- exceeding `max_steps` returns `status == "failed"`.

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/test_agent.py -q`

Expected: FAIL because `agent.py` does not exist.

- [ ] **Step 3: Implement the smallest readable loop**

Keep all state in one `AgentState` dataclass. The executor is an injected async callable so `agent.py` imports neither DeepSeek nor local tool modules. Append the complete assistant message before any tool-result messages.

- [ ] **Step 4: Verify the loop**

Run: `uv run pytest tests/test_agent.py -q`

Expected: all loop tests pass.

- [ ] **Step 5: Commit**

```bash
git add src/coding_agent/agent.py tests/fakes.py tests/test_agent.py
git commit -m "feat: add explicit agent loop"
```

### Task 3: DeepSeek Non-Streaming Client

**Files:**
- Create: `src/coding_agent/deepseek.py`
- Create: `tests/test_deepseek.py`

**Interfaces:**
- Consumes: `AssistantTurn`, `ToolCall`, and `ChatModel` from Task 2
- Produces: `DeepSeekClient(api_key: str, model: str = "deepseek-flash", base_url: str = "https://api.deepseek.com", sdk_client: AsyncOpenAI | None = None)`
- Produces: `DeepSeekClient.complete(messages, tools) -> AssistantTurn`

- [ ] **Step 1: Write failing request-mapping tests**

Using `AsyncMock`, assert the SDK receives `model="deepseek-flash"`, the provided messages and tools, `stream=False`, and `extra_body={"thinking": {"type": "disabled"}}`. Assert a returned assistant tool call preserves its ID, name, raw JSON arguments, message, and text. The optional `on_text` argument is accepted but only invoked after streaming is added in Task 10.

- [ ] **Step 2: Add retry classification tests**

Assert 429, 500, 503, 504, connection failures, and timeouts retry no more than three attempts. Assert 400, 401, 402, and 422 fail immediately with a user-readable exception that never includes the API key.

- [ ] **Step 3: Run the tests to verify they fail**

Run: `uv run pytest tests/test_deepseek.py -q`

Expected: FAIL because `DeepSeekClient` does not exist.

- [ ] **Step 4: Implement `DeepSeekClient.complete`**

Use `AsyncOpenAI` with SDK retries disabled so the project's explicit three-attempt loop is the only retry layer. Use `asyncio.sleep` with exponential delay and small jitter. Do not implement thinking or Responses API.

- [ ] **Step 5: Verify DeepSeek mapping**

Run: `uv run pytest tests/test_deepseek.py -q`

Expected: all mocked API tests pass without network access.

- [ ] **Step 6: Commit**

```bash
git add src/coding_agent/deepseek.py tests/test_deepseek.py
git commit -m "feat: add DeepSeek chat client"
```

### Task 4: Workspace Boundary, Listing, and Reading

**Files:**
- Create: `src/coding_agent/workspace.py`
- Create: `src/coding_agent/tools/__init__.py`
- Create: `src/coding_agent/tools/files.py`
- Create: `tests/test_workspace.py`
- Create: `tests/test_files.py`

**Interfaces:**
- Produces: `Workspace(root: Path)` with canonical absolute `root`
- Produces: `Workspace.resolve(relative_path: str, *, for_write: bool = False) -> Path`
- Produces: `Workspace.summary() -> str`
- Produces Pydantic inputs `ListFilesInput`, `ReadFileInput`, `SearchTextInput`, `EditFileInput`, and `RunCommandInput`
- Produces: `list_files(workspace, input) -> ToolResult`
- Produces: `read_file(workspace, input) -> ToolResult`
- Produces: `tool_definitions(include_edit: bool = True) -> list[dict[str, Any]]`

- [ ] **Step 1: Write failing workspace safety tests**

Assert `Workspace.resolve` accepts a normal child and rejects `..`, an absolute outside path, a symlink/junction resolving outside, and any write below `.git`. For a new file, assert the resolved parent must already remain inside the workspace.

- [ ] **Step 2: Write failing list/read tests**

Assert listing skips `.git`, `.venv`, `node_modules`, caches, and build directories; honors result and depth limits; and includes untracked nonignored files in a Git fixture. Assert reading returns numbered text, total lines, SHA-256, and a truncation marker at 400 lines or 64 KiB. Assert binary input returns an error.

- [ ] **Step 3: Run the tests to verify they fail**

Run: `uv run pytest tests/test_workspace.py tests/test_files.py -q`

Expected: FAIL because workspace and file tools do not exist.

- [ ] **Step 4: Implement workspace, Pydantic schemas, list, and read**

Use `Path.resolve(strict=False)` plus a resolved-parent check for new paths. For Git listing, invoke only the fixed internal command `git ls-files --cached --others --exclude-standard`; fall back to `os.scandir` without following symlinks.

- [ ] **Step 5: Verify file discovery and boundaries**

Run: `uv run pytest tests/test_workspace.py tests/test_files.py -q`

Expected: all tests pass.

- [ ] **Step 6: Commit**

```bash
git add src/coding_agent/workspace.py src/coding_agent/tools tests/test_workspace.py tests/test_files.py
git commit -m "feat: add safe workspace read tools"
```

### Task 5: Search and Context Bounds

**Files:**
- Create: `src/coding_agent/tools/search.py`
- Create: `src/coding_agent/context.py`
- Create: `tests/test_search.py`
- Create: `tests/test_context.py`

**Interfaces:**
- Consumes: `Workspace`, `SearchTextInput`, `ToolResult`
- Produces: `search_text(workspace, input) -> ToolResult`
- Produces: `truncate_for_model(text: str, limit: int, *, head_ratio: float = 0.5) -> tuple[str, bool]`
- Produces: `initial_messages(system_prompt: str, workspace_summary: str, task: str) -> list[dict[str, str]]`

- [ ] **Step 1: Write failing search tests**

Assert a fixed fake `rg` result is normalized to `path:line:text`, matches are capped at 100 by default, invalid regex is model-visible, and the Python fallback finds the same text while skipping excluded and binary files.

- [ ] **Step 2: Write failing context tests**

Assert the initial message order is system, workspace context, user task. Assert oversized content retains head and tail, contains an explicit omitted-character marker, and never exceeds the requested limit.

- [ ] **Step 3: Run the tests to verify they fail**

Run: `uv run pytest tests/test_search.py tests/test_context.py -q`

Expected: FAIL because the functions do not exist.

- [ ] **Step 4: Implement search and deterministic truncation**

Use `shutil.which("rg")`; use `asyncio.create_subprocess_exec` for `rg` without shell interpolation. The fallback scans text files returned by the same workspace exclusions. Do not add summaries or tokenizers.

- [ ] **Step 5: Verify search and bounds**

Run: `uv run pytest tests/test_search.py tests/test_context.py -q`

Expected: all tests pass.

- [ ] **Step 6: Commit**

```bash
git add src/coding_agent/tools/search.py src/coding_agent/context.py tests/test_search.py tests/test_context.py
git commit -m "feat: add bounded code search and context"
```

### Task 6: Exact and Atomic File Editing

**Files:**
- Modify: `src/coding_agent/tools/files.py`
- Modify: `src/coding_agent/tools/__init__.py`
- Modify: `tests/test_files.py`

**Interfaces:**
- Consumes: `Workspace`, `EditFileInput`, `ToolResult`
- Produces: `edit_file(workspace, input) -> ToolResult`
- `EditFileInput` fields are `path`, `old_text`, `new_text`, and optional `expected_sha256`; the hash is required for existing files and must be absent for creation.

- [ ] **Step 1: Write failing edit tests**

Assert these exact cases:

- absent path plus empty `old_text` creates a UTF-8 file;
- one exact match replaces only that occurrence and returns a unified diff, changed path, and new hash;
- zero matches returns an error and identical bytes;
- multiple matches returns an error and identical bytes;
- stale SHA-256 returns an error and identical bytes;
- a simulated replace failure leaves the old file intact and removes the temporary file;
- invalid Pydantic fields and hallucinated extra fields become model-visible validation errors.

- [ ] **Step 2: Run the edit tests to verify they fail**

Run: `uv run pytest tests/test_files.py -q`

Expected: new edit tests fail.

- [ ] **Step 3: Implement exact replacement and atomic write**

Build the candidate bytes entirely in memory, compute the diff before writing, write a same-directory temporary file, flush it, preserve the existing permission bits where applicable, and use `os.replace`. Do not add fuzzy matching or patch parsing.

- [ ] **Step 4: Verify editing**

Run: `uv run pytest tests/test_files.py -q`

Expected: all list, read, create, edit, and failure tests pass.

- [ ] **Step 5: Commit**

```bash
git add src/coding_agent/tools/files.py src/coding_agent/tools/__init__.py tests/test_files.py
git commit -m "feat: add safe exact file editing"
```

### Task 7: Permissions and Command Execution

**Files:**
- Create: `src/coding_agent/permissions.py`
- Create: `src/coding_agent/tools/command.py`
- Modify: `src/coding_agent/tools/__init__.py`
- Create: `tests/test_permissions.py`
- Create: `tests/test_command.py`

**Interfaces:**
- Produces: `Decision = Literal["allow", "ask", "deny"]`
- Produces: `PermissionPolicy(auto: bool = False).check(tool_name: str, arguments: BaseModel) -> Decision`
- Produces: `PermissionPolicy.remember_all_edits() -> None`
- Produces: `run_command(workspace, input, on_output, cancel_event) -> ToolResult`
- Produces: `LocalTools(workspace, policy, io).execute(call: ToolCall) -> ToolResult`

- [ ] **Step 1: Write failing permission tests**

Assert read/list/search are allowed, sensitive reads ask, edits ask, commands ask, all workspace/path denies win over `--auto`, remembered edits only affect `edit_file`, and command approval is never cached.

- [ ] **Step 2: Write failing command tests**

On Windows, assert a Python child command returns exit code and interleaved stdout/stderr, `cwd` stays inside the workspace, model-visible output is at most 40 KiB with head/tail marker, timeout kills a spawned child process tree, and cancellation produces an error result without a live child.

- [ ] **Step 3: Run the tests to verify they fail**

Run: `uv run pytest tests/test_permissions.py tests/test_command.py -q`

Expected: FAIL because permissions and command execution do not exist.

- [ ] **Step 4: Implement permissions and Windows subprocess control**

Use `asyncio.create_subprocess_shell` with the workspace `cwd`. Stream decoded output to `on_output`. On timeout or cancellation, terminate the Windows tree with `taskkill /PID <pid> /T /F`, wait for exit, and return a bounded error. The CLI must display the exact command and cwd before approval.

- [ ] **Step 5: Implement the fixed dispatcher**

Use a `match` statement over the five literal tool names. Validate raw JSON with the matching Pydantic class configured with `extra="forbid"` before permissions or execution. Unknown names and validation errors return `ToolResult(is_error=True)`. `LocalTools` also receives `allow_edit: bool`; when false, it denies `edit_file` even if a model hallucinates a call that was not present in its tool definitions.

- [ ] **Step 6: Verify side effects and cancellation**

Run: `uv run pytest tests/test_permissions.py tests/test_command.py -q`

Expected: all permission and process tests pass, including no residual child process.

- [ ] **Step 7: Commit**

```bash
git add src/coding_agent/permissions.py src/coding_agent/tools tests/test_permissions.py tests/test_command.py
git commit -m "feat: add approvals and command execution"
```

### Task 8: Verification Gate, Prompts, and Runnable CLI

**Files:**
- Create: `src/coding_agent/prompts.py`
- Modify: `src/coding_agent/agent.py`
- Modify: `src/coding_agent/cli.py`
- Modify: `tests/test_agent.py`
- Modify: `tests/test_cli.py`

**Interfaces:**
- Produces: `development_prompt() -> str`
- Consumes all prior task interfaces to assemble a runnable `coding-agent run`
- `run_command` with successful exit and `purpose="verify"` sets `ToolResult.verification_command`

- [ ] **Step 1: Write failing verification-gate tests**

Assert a changed file followed by a text-only response injects a verification reminder. Assert a failed verify does not clear the dirty state, a successful verify after the latest edit returns `status="verified"`, a later edit makes it dirty again, and two ignored reminders end with `status="unverified"`.

- [ ] **Step 2: Write failing CLI assembly tests**

Patch `DeepSeekClient` and `LocalTools`; assert `run PROMPT` builds the workspace at `Path.cwd()`, passes `DEEPSEEK_API_KEY`, defaults to `deepseek-flash`, honors `--model`, `--max-steps`, and `--auto`, and returns a nonzero code with a concise message when the key is absent. Assert `run` without a prompt calls `input()` once and does not start a REPL.

- [ ] **Step 3: Run the tests to verify they fail**

Run: `uv run pytest tests/test_agent.py tests/test_cli.py -q`

Expected: new verification and assembly tests fail.

- [ ] **Step 4: Implement prompts, verification state, and TerminalIO**

The development prompt requires inspection before editing, small exact edits, relevant verification, and truthful final reporting. `TerminalIO` uses Rich only for rendering and approval prompts; decisions remain in `permissions.py`.

- [ ] **Step 5: Wire the run command end to end**

Create the initial messages from system prompt, workspace summary, and task. Use the development tool definitions, one `DeepSeekClient`, one `LocalTools`, and one `CodingAgent`. Catch expected configuration and cancellation errors at the CLI boundary.

- [ ] **Step 6: Verify the runnable non-streaming CLI**

Run: `uv run pytest tests/test_agent.py tests/test_cli.py -q`

Run without a key: `uv run coding-agent run "hello"`

Expected: tests pass; manual command exits cleanly and explains that `DEEPSEEK_API_KEY` is required.

- [ ] **Step 7: Commit**

```bash
git add src/coding_agent/prompts.py src/coding_agent/agent.py src/coding_agent/cli.py tests/test_agent.py tests/test_cli.py
git commit -m "feat: complete verified development loop"
```

### Task 9: Read-Only Review Mode

**Files:**
- Modify: `src/coding_agent/prompts.py`
- Modify: `src/coding_agent/cli.py`
- Create: `tests/test_review.py`

**Interfaces:**
- Produces: `review_prompt(diff_scope: str) -> str`
- Produces internal `collect_review_scope(workspace, *, staged: bool, base: str | None) -> str`
- Review calls `tool_definitions(include_edit=False)`, constructs `LocalTools(..., allow_edit=False)`, and uses the same `CodingAgent`

- [ ] **Step 1: Write failing Git-scope tests**

In temporary Git repositories, assert:

- default review includes staged and unstaged tracked changes plus unignored untracked text files;
- `--staged` includes only index-vs-HEAD changes;
- `--base REF` uses `merge-base(REF, HEAD)..HEAD` and excludes working-tree changes;
- review tool definitions contain no `edit_file`, and a hallucinated direct `edit_file` call is denied by the executor;
- tracked file hashes are unchanged after a scripted review, while ignored test caches are permitted.

- [ ] **Step 2: Write failing finding-format tests**

Assert the prompt requires severity, file, line, impact, and suggested fix; it permits an explicit no-findings result and forbids quota-filling.

- [ ] **Step 3: Run the tests to verify they fail**

Run: `uv run pytest tests/test_review.py -q`

Expected: FAIL because review behavior is not implemented.

- [ ] **Step 4: Implement review scope and prompt**

Use fixed `git` argument arrays without shell interpolation. Treat non-Git directories as whole-workspace review and tell the model that no diff is available. Do not create `review.py`.

- [ ] **Step 5: Verify review mode**

Run: `uv run pytest tests/test_review.py -q`

Expected: all scope and read-only tests pass.

- [ ] **Step 6: Commit**

```bash
git add src/coding_agent/prompts.py src/coding_agent/cli.py tests/test_review.py
git commit -m "feat: add read-only code review mode"
```

### Task 10: Streaming, Product E2E, and Documentation

**Files:**
- Modify: `src/coding_agent/deepseek.py`
- Modify: `src/coding_agent/agent.py`
- Modify: `src/coding_agent/cli.py`
- Modify: `README.md`
- Modify: `tests/test_deepseek.py`
- Create: `tests/test_e2e.py`

**Interfaces:**
- Implements streaming through the existing optional `on_text` parameter on `ChatModel.complete`
- Preserves all result types and non-streaming semantics

- [ ] **Step 1: Write failing stream aggregation tests**

Feed synthetic SDK chunks where text and two tool calls arrive across multiple indexes and fragmented argument strings. Assert text is emitted once in order and final `ToolCall.arguments_json` exactly concatenates its own fragments. Assert cancellation closes the stream.

- [ ] **Step 2: Write failing scripted E2E tests**

Use `FakeModel`, real tools, temporary workspaces, and approval fakes for three scenarios:

1. empty directory creates a minimal Python module and test, then a scripted verify command succeeds;
2. existing buggy fixture is searched, read, edited, fails once, is corrected, and passes verification;
3. review reports a seeded defect and leaves all tracked files unchanged.

- [ ] **Step 3: Run the tests to verify they fail**

Run: `uv run pytest tests/test_deepseek.py tests/test_e2e.py -q`

Expected: stream and E2E tests fail.

- [ ] **Step 4: Implement streaming without changing the loop**

Set `stream=True`, aggregate deltas inside `deepseek.py`, and return the same `AssistantTurn` used by non-streaming tests. Agent logic must not know about SSE or chunk indexes.

- [ ] **Step 5: Complete README**

Document installation with uv, `DEEPSEEK_API_KEY`, all CLI examples, the five tools, approval behavior, the non-sandbox warning, Windows-only support, and how to run normal and opt-in live tests.

- [ ] **Step 6: Run full verification**

Run: `uv run pytest -q`

Run: `uv run ruff check .`

Run: `uv run ty check`

Expected: all tests and checks pass.

- [ ] **Step 7: Run an opt-in live DeepSeek smoke test**

When `DEEPSEEK_API_KEY` and account balance are available, run a marked test against a temporary directory. The test asks DeepSeek to create a one-function Python project and verify it. Never run this test by default and never log the key.

- [ ] **Step 8: Commit**

```bash
git add src README.md tests
git commit -m "feat: finish streaming CLI coding agent MVP"
```

## Final Verification

- [ ] `uv run pytest -q` passes.
- [ ] `uv run ruff check .` passes.
- [ ] `uv run ty check` passes.
- [ ] `uv run coding-agent --help` and both command help pages render correctly.
- [ ] A missing API key fails without a traceback or secret exposure.
- [ ] The three scripted E2E scenarios pass on Windows 11.
- [ ] If credentials are available, the opt-in live smoke test passes in a temporary workspace.
- [ ] `git status --short` contains no unexplained generated files.

