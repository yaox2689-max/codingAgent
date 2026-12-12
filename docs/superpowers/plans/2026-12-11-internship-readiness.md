# Internship readiness implementation plan

> **For agentic workers:** Use subagent-driven-development for the telemetry component and native integration. Use requesting-code-review before completion.

**Goal** Deliver inspectable code intelligence, execution telemetry and reproducible evaluation for a Python / AI application internship demonstration.

**Architecture** Extend the existing tool registry and Agent Loop. Share model telemetry across compaction and child agents, persist metrics and events with sessions, and reuse the runtime in isolated evaluation cases.

**Tech Stack** Python 3.12, AST, asyncio, existing SDK and Pydantic, pytest, Ruff and ty.

**Spec** `docs/superpowers/specs/2026-12-11-internship-readiness-design.md`

## Global constraints

- Preserve run/chat/review, provider resume, permissions and checkpoint behavior.
- Keep model/file data out of structured trace events.
- Distinguish offline baseline reports from real model results.
- Extend the existing dependencies and local tool implementations.

## Review focus

- Shared budgets must cover compaction and child model calls without being reset by children.
- Missing usage and usage-only streamed chunks must produce accurate coverage.
- Recursive symbol discovery must obey per-file read permissions and ignore private state.
- Persisted metrics must load from records created before this feature.
- Evaluation must reject a claimed success when independent reference checks fail.

## Task 1 — Telemetry and provider usage

- [x] Implement usage data, shared telemetry, per-turn model-call budgets and tool/model events.
- [x] Extend streamed provider adapters with usage and an optional output-token cap.
- [x] Verify retry/fallback, cancellation, compaction/child budget sharing and existing core tests.

## Task 2 — Python code intelligence

- [x] Implement bounded AST outlines and ranked symbol search with content-based caching.
- [x] Register both tools, inherit read permissions and expose them in read-only children.
- [x] Test syntax errors, nested/async symbols, stale cache and denied recursive files.

## Task 3 — Persistence and CLI

- [x] Persist metrics with legacy defaults and bounded structured trace logs.
- [x] Wire budget/output limits, `/stats` and `trace` through normal CLI paths.
- [x] Test interruption, resume, trace privacy and provider compatibility.

## Task 4 — Evaluation and demonstration

- [x] Implement isolated offline/real-provider evaluation with independent checks and JSON reports.
- [x] Run actual CLI evaluation and test failed-check scoring plus concurrency-conflict recovery.
- [x] Document architecture, demo commands, measured results and implementation limitations.
- [x] Complete full verification, package inspection and an independent code review.

## Verification

Completed 2026-12-12: 289 offline tests passed, one live opt-in test skipped;
Ruff, ty, wheel/source build and wheel-loaded CLI smoke passed. Offline baseline
4/4 passed. An explicitly authorized DeepSeek repair run passed using five calls
within an eight-call budget; the earlier six-call budget failure is retained.
See `docs/validation.md` for evidence and limits.
