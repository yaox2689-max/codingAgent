# Project-folder Launch Implementation Plan

> **For agentic workers:** Use executing-plans for native implementation, followed by a fresh requesting-code-review review. Preserve the existing working-tree improvements.

**Goal:** Install Coding Agent once and open it directly from any project folder.

**Architecture:** Add a personal model profile alongside the existing provider
resolver; normalize the default invocation to chat; retain current-directory
workspace ownership and install the existing entry point as a uv tool.

**Tech Stack:** Python 3.12, argparse, Pydantic, existing atomic writes, uv, pytest.

**Spec:** `docs/superpowers/specs/2026-12-12-project-launch-design.md`

## Global Constraints

- Preserve existing run/chat/review/evaluate/session behavior and pending changes.
- Keep project instructions, approvals and state in the caller's workspace.
- Do not print credentials or automatically load a target project's `.env`.
- Save personal credentials only through an explicit configure operation.
- Avoid adding the agent as a dependency of the target project.

## Review Focus

- Switching providers must not reuse another provider's saved key or model.
- Environment overrides must work with saved profiles and resumed sessions.
- A missing/corrupt profile must produce a concise, non-sensitive setup error.
- Default chat from another directory must inspect that directory, not the checkout.
- A global installation must use its own interpreter and preserve target environments.

## Task 1: Personal model configuration

**Files:** Create `src/coding_agent/user_config.py`, `tests/test_user_config.py`;
modify `providers.py`, `cli.py`; add isolated config test fixture.

- [x] Write failing tests for round-trip/private repr, precedence, provider isolation and invalid records.
- [x] Add bounded, atomic personal profile load/save and resolver fallback arguments.
- [x] Add `configure` with hidden interactive input and explicit `--from-env` import.
- [x] Verify config, provider selection, resume and privacy regressions.

## Task 2: Default startup and installation

**Files:** Modify `cli.py`, README and `docs/demo.md`; create `tests/test_project_launch.py`.

- [x] Write failing tests for no arguments, an initial task, top-level chat flags and correct workspace/banner.
- [x] Normalize default invocation to chat while retaining existing named commands and help.
- [x] Document global installation, personal configuration and actual project use first.
- [x] Run focused tests, independent review and full offline checks/build.
- [x] Install the global tool, update PATH and verify its executable from a separate project directory without live API calls.

## Evidence

304 tests passed, one live opt-in test skipped; Ruff, ty, build and package checks
passed. Global executable installed and user PATH updated. Actual catRAG startup
displayed the correct workspace and exited successfully without a model request.
See `docs/validation.md` for the full record.
