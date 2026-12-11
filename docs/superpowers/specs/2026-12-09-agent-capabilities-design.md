# Persistent and extensible CLI agent

The user requested completion of session recovery and compaction, project instructions
and permission rules, file checkpoints, Skills, Hooks, MCP and subagents. This builds
on the existing chat, run, review and verified tool loop.

## Implementation decisions

Use the existing Python 3.12 CLI and standard library storage and process primitives.
Keep the DeepSeek provider and existing file and command tools. Local state belongs in
`.coding-agent/state/`, is ignored by Git and unavailable to model file tools. A session
records its workspace, model, complete tool-paired conversation, verification state and
checkpoints. Writes must be atomic. Concurrent resume of one session must fail clearly.
Save at each complete tool result, on final messages and on failures. An interrupted
multi-tool message must receive explicit interrupted results for unfinished calls and
retain an unverified state. Resuming reloads current project instructions and approval
policy. Permission approvals never persist across process restarts.

`chat --resume [ID]` resumes an ID or the most recent session in the workspace.
`sessions` lists local IDs. `/compact` summarizes old history using the provider with
no tools, retains recent complete user turns, and preserves the system prompt and
verification state. A character budget triggers the same operation before a request.
Oversized single turns produce a clear recoverable error rather than silent truncation.

Load root `AGENTS.md` and `CLAUDE.md` automatically and nested instructions when file
tools address their subtree. `.coding-agent/settings.toml` defines permission rules
with tool name, path glob or command glob and allow/ask/deny. Deny wins, then ask, then
allow, then the existing default. Workspace boundaries and sensitive-file prompts
remain enforced. Model edits to configuration require explicit per-edit approval.

Each user task gets a checkpoint for files edited by `edit_file`. Snapshots retain
before/after bytes, including new files, and persist with the session. `/checkpoints`
lists them and `/rewind ID` restores after confirmation and conflict checks. All paths
are validated before restoration. A later user modification causes a conflict. Restore
marks the workspace unverified and adds a conversation note. Shell and remote side
effects are outside checkpoint coverage.

Skills are discovered in `.agents/skills/*/SKILL.md` and `.coding-agent/skills/*/SKILL.md`.
Expose a catalog plus `load_skill`, and support `/skill NAME [arguments]`. Skill content
does not grant permissions or execute embedded commands automatically.

Hooks use settings entries for before/after tool events, with a tool glob, command,
working directory and timeout. Show and approve commands through the existing policy.
Pass structured JSON on stdin. A failed before hook blocks the action. A failed after
hook preserves the actual tool result and leaves validation pending. Hook output is
bounded and process trees are cleaned up on timeout/cancellation.

MCP uses configured stdio servers, initializes JSON-RPC, discovers paginated tools and
maps them to namespaced model tool definitions. Starting a server and invoking a tool
require the applicable approval. Bound messages/timeouts and close processes on every
exit. Treat results as untrusted evidence and mark potentially changed state unverified.
This iteration implements the stdio tools capability.

Expose `delegate_task` for a bounded read-only subagent using its own model context and
read/search/list tools. Inherit workspace boundaries, project instructions and current
permissions. Return its summary to the parent. Child tools exclude shell, writes, MCP,
hooks and recursive delegation. Child failure is an ordinary tool error.

## Alternatives and constraints

Extending the existing loop avoids a second execution framework. SQLite or atomic JSON
are suitable local stores. Use narrow modules with explicit interfaces, offline tests
and no provider calls during normal verification. The user delegated implementation
choices through their request to finish the listed capabilities. Execution and review
continue in the current checkout, including the preceding uncommitted chat changes.

## Acceptance

CLI integration tests cover save/restart/resume, complete tool pairings after failure,
compaction and pending verification, project instructions and deny rules, checkpoint
conflicts/restore, a local test MCP server, hook denial/failure, and isolated delegation.
Run the complete offline pytest suite, Ruff, ty and packaging checks. Document usable
configuration examples and implementation limits in README.
