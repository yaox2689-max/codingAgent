# Observable and evaluable coding agent

The intended audience is a Python / AI application development internship interview.
The next deliverable adds code intelligence, observable execution and reproducible
evaluation to the existing persisted multi-provider CLI. These are implementation
choices made for the user's request to improve the project and pass its tests.

## Code intelligence

Add `get_file_outline` and `find_symbols` through the normal model tool registry,
executor, permission policy and read-only subagent. Use Python AST to extract qualified
class/function names, signatures, source lines and first-line docstrings without
executing source. Search is deterministic and ranked, bounded by files/results/bytes.
An in-memory content-hash cache invalidates on edits. Reuse existing discovery rules.
Denied files and agent state must never enter output, including recursive searches.
Syntax errors produce useful diagnostics and do not prevent searching other files.

## Runtime measurement and budgets

Add optional response usage metadata and shared model telemetry. Track model calls,
failures, returned input/output/cached tokens, usage coverage, model and tool duration,
tool calls/errors and compactions. Shared telemetry includes summary requests and
read-only subagent requests. Model-call budgets reset per user turn and stop before
launching an additional call. Provider output-token caps are optional.

Request streamed usage when supported. A backend rejecting the optional stream-usage
parameter is retried once without it, before any output is emitted. Missing usage is
reported as unknown coverage. Every supported provider still follows its existing
request, retry and error-sanitization contracts.

Metrics persist with sessions and default cleanly for older records. Store bounded
structured event logs under the existing private state directory. Events contain
timing, event types, tool names and status, omitting prompts, file bodies, tool
arguments, API credentials and raw exception messages. Expose `/stats` and a `trace`
CLI command. Persist interruption and budget exhaustion through existing checkpoints.

## Reproducible evaluation

Add an `evaluate` command with bundled create-project, repair-bug, edit-conflict and
read-only-review cases. Default execution uses a deterministic offline baseline through
the actual Agent Loop and local tools, including real subprocess verification. An
explicit provider selection runs the same cases with a real model. Each case receives
an isolated temporary workspace, bounded model calls, output tokens, steps and time.
Reference checks independently determine success. Report success criteria, statuses,
timings, model/tool counts and observed token usage in machine-readable JSON.
The report identifies offline baseline and real provider runs separately.

## Demonstration and verification

Document a short demo and the architecture decisions an interviewer can inspect.
An offline score measures the harness's deterministic baseline. Live scores require
the configured provider and are never inferred from offline tests. Keep all existing
entry points, approval boundaries, persistence and multi-provider resume behavior.
Use the existing dependencies. Run focused regressions, the full offline suite,
Ruff, ty, packaging and the actual CLI evaluation. Existing Git identity stays user-owned.
