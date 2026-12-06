# GitHub Public Release Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the Coding Agent repository safe, understandable, and continuously verified when published as a public GitHub repository.

**Architecture:** Keep private values outside Git in an ignored `.env` and use uv's native env-file loading rather than adding runtime code. Treat release metadata, community documentation, and GitHub automation as repository contracts covered by one focused pytest module. Keep publishing external: no remote creation, merge, push, PyPI workflow, or repository-setting mutation.

**Tech Stack:** Python 3.12+, uv, pytest, Ruff, ty, GitHub Actions, Dependabot, Apache-2.0, Gitleaks.

**Spec:** `docs/superpowers/specs/2026-12-05-github-public-release-design.md`

## Global Constraints

- The user performs the merge to `main`, remote creation, push, and visibility change.
- Real secrets never enter Git, logs, test output, example files, or tool responses.
- `.env.example` contains only empty placeholders; the local `.env` remains ignored.
- Do not add a dotenv dependency; commands load `.env` with `uv run --env-file .env`.
- License is Apache-2.0 with non-personal holder text `Coding Agent contributors`.
- CI supports Windows only and Python 3.12, 3.13, and 3.14.
- GitHub Actions are pinned to full verified SHAs: checkout `3d3c42e5aac5ba805825da76410c181273ba90b1` and setup-uv `c771a70e6277c0a99b617c7a806ffedaca235ff9`.
- No PyPI publishing, release workflow, hosted docs, coverage gate, pre-commit framework, or product behavior changes.

## Review Focus

1. `.env`, `.env.local`, and `.envrc` must stay ignored while `.env.example` remains trackable; Task 1 tests `git check-ignore` for every case.
2. The example file must not accidentally acquire a real value; Task 1 parses each non-comment assignment and requires an empty value.
3. License text, package SPDX metadata, and README must all say Apache-2.0; Task 1 tests all three sources.
4. Workflow `uses:` references must be immutable 40-character SHAs and credentials must not persist; Task 2 parses the workflow text and checks both conditions.
5. A clean archive must install and run without the maintainer's `.env`, virtualenv, or caches; Task 3 extracts `git archive HEAD` and follows the README verification path.

---

## File Map

- `.gitignore`: private environment and generated-file exclusions.
- `.env.example`: public configuration schema with empty values only.
- `.env`: ignored local placeholder; never staged or committed.
- `LICENSE`: complete Apache License 2.0 text.
- `pyproject.toml`: matching SPDX license expression.
- `README.md`: public installation, env-file, external-workspace, contribution, security, and license instructions.
- `SECURITY.md`: private vulnerability reporting policy.
- `CONTRIBUTING.md`: reproducible contributor workflow.
- `.editorconfig`: cross-editor whitespace and encoding contract.
- `.github/workflows/ci.yml`: Windows test/quality/build checks.
- `.github/dependabot.yml`: weekly Python and Actions dependency updates.
- `tests/test_release_readiness.py`: executable repository-release contract.

### Task 1: Secret Boundary and License Contract

**Files:**
- Modify: `.gitignore`
- Create locally, never stage: `.env`
- Create: `.env.example`
- Create: `LICENSE`
- Modify: `pyproject.toml`
- Modify: `README.md`
- Create: `tests/test_release_readiness.py`

**Interfaces:**
- Produces: ignored local `.env` loaded explicitly by documented uv commands.
- Produces: public `.env.example` with the exact assignment `DEEPSEEK_API_KEY=`.
- Produces: consistent Apache-2.0 declarations consumed by Task 2 documentation tests.

- [ ] **Step 1: Write failing secret-boundary tests**

Add `test_private_env_variants_are_ignored_but_example_is_trackable()` using `git check-ignore`, and `test_env_example_contains_only_empty_assignments()` that parses non-comment lines and asserts the exact key set is `{"DEEPSEEK_API_KEY"}` with empty values.

- [ ] **Step 2: Run the tests to verify RED**

Run: `uv run --no-sync pytest tests/test_release_readiness.py -q`

Expected: FAIL because `.env.example` and ignore rules do not exist.

- [ ] **Step 3: Implement the environment-file boundary**

Append `.env`, `.env.*`, and `.envrc` ignores followed by `!.env.example`. Create committed `.env.example` and ignored local `.env`, both containing only `DEEPSEEK_API_KEY=`. Update README setup and all live examples to use `uv run --env-file .env`; explain that the maintainer must rotate and insert the real key locally.

- [ ] **Step 4: Verify secret-boundary tests GREEN**

Run: `uv run --no-sync pytest tests/test_release_readiness.py -q`

Expected: the environment tests pass, and `git status --short --untracked-files=all` does not list `.env`.

- [ ] **Step 5: Write failing license-consistency test**

Add `test_apache_license_is_consistent()` using `tomllib` to assert `project.license == "Apache-2.0"`, the root license names `Apache License` and `Version 2.0`, and README names `Apache-2.0`.

- [ ] **Step 6: Run the license test to verify RED**

Run: `uv run --no-sync pytest tests/test_release_readiness.py::test_apache_license_is_consistent -q`

Expected: FAIL because license artifacts are absent.

- [ ] **Step 7: Add Apache-2.0 metadata and documentation**

Add the unmodified Apache License 2.0 legal text with a separate `Copyright 2026 Coding Agent contributors` notice, set the PEP 639 SPDX expression in `pyproject.toml`, and add a matching README License section.

- [ ] **Step 8: Verify Task 1 and commit**

Run: `uv run --no-sync pytest tests/test_release_readiness.py -q`

Run: `uv build`

Expected: tests pass and wheel/sdist build. Inspect archive member names and confirm no `.env` file is present.

```powershell
git add .gitignore .env.example LICENSE pyproject.toml README.md tests/test_release_readiness.py uv.lock
git commit -m "chore: add public release metadata"
```

Do not add `.env`.

### Task 2: Community Files and Hardened GitHub Automation

**Files:**
- Create: `SECURITY.md`
- Create: `CONTRIBUTING.md`
- Create: `.editorconfig`
- Create: `.github/workflows/ci.yml`
- Create: `.github/dependabot.yml`
- Modify: `README.md`
- Modify: `tests/test_release_readiness.py`

**Interfaces:**
- Consumes: Task 1's uv env-file and verification commands.
- Produces: PR/push checks named by the workflow and weekly grouped dependency updates.

- [ ] **Step 1: Write failing public-repository contract tests**

Add `test_public_repository_files_exist_and_are_linked()` asserting SECURITY, CONTRIBUTING, and EditorConfig exist and README links the two Markdown policies. Add `test_ci_is_windows_only_least_privilege_and_sha_pinned()` asserting `windows-2022`, Python `3.12`, `3.13`, `3.14`, top-level `permissions: {}`, job `contents: read`, `persist-credentials: false`, required test/Ruff/ty/build commands, and every `uses:` revision matches `[0-9a-f]{40}`. Add `test_dependabot_monitors_python_and_actions()` asserting both ecosystems and weekly schedules.

- [ ] **Step 2: Run the tests to verify RED**

Run: `uv run --no-sync pytest tests/test_release_readiness.py -q`

Expected: FAIL because the five public-repository files are absent.

- [ ] **Step 3: Add concise community policies**

Create SECURITY with GitHub Private Vulnerability Reporting instructions and a public-issue prohibition for secrets. Create CONTRIBUTING with uv setup, environment handling, the exact required checks, focused PR expectations, and a no-secret rule. Add an EditorConfig for UTF-8, LF, final newline, trailing-whitespace trimming, and four-space Python/YAML indentation. Link policies from README.

- [ ] **Step 4: Add pinned Windows CI**

Create a workflow for pushes to `main` and pull requests. Use checkout SHA `3d3c42e5aac5ba805825da76410c181273ba90b1` (`v7.0.1`) and setup-uv SHA `c771a70e6277c0a99b617c7a806ffedaca235ff9` (`v9.0.0`), disable persisted credentials, set `permissions: {}` globally and `contents: read` on jobs, test Python 3.12/3.13/3.14 on `windows-2022`, and run locked sync, pytest, Ruff, ty, and build.

- [ ] **Step 5: Add Dependabot**

Create weekly `pip` and `github-actions` entries at `/`, group non-major updates, and cap open PRs to avoid noise.

- [ ] **Step 6: Verify Task 2 and commit**

Run: `uv run --no-sync pytest tests/test_release_readiness.py -q`

Run: `uv run --no-sync pytest -q`

Run: `uv run --no-sync ruff check .`

Run: `uv run --no-sync ty check`

Expected: all release-contract and existing tests/checks pass.

```powershell
git add SECURITY.md CONTRIBUTING.md .editorconfig .github README.md tests/test_release_readiness.py
git commit -m "ci: prepare repository for public contributions"
```

### Task 3: Final Public-Release Audit

**Files:**
- No tracked file changes expected.

**Interfaces:**
- Consumes: complete Tasks 1-2 repository contract.
- Produces: evidence for the user to merge to `main` and publish safely.

- [ ] **Step 1: Re-run secret scans with redaction**

Use Gitleaks 8.30.1 against `git --log-opts="--all --reflog"` and a clean `git archive HEAD` tree with `--redact=100`. Report only rule, path, commit, and line metadata if findings exist; never print secret values.

Expected: zero findings. Any finding stops publication; do not create ignore exceptions without user review.

- [ ] **Step 2: Validate build artifacts**

Run: `uv build`

Inspect wheel and sdist members and assert neither contains `.env`, caches, virtualenvs, `.git`, or local paths. Confirm package metadata reports `License-Expression: Apache-2.0`.

- [ ] **Step 3: Verify a clean archive like an outsider**

Extract `git archive HEAD` into a new temporary directory. Run locked uv sync and the README help/test commands without copying the maintainer's `.env`; the CLI must fail concisely only when an API-backed task is attempted without a key.

- [ ] **Step 4: Run final quality gates**

Run: `uv run --no-sync pytest -q`

Run: `uv run --no-sync ruff check .`

Run: `uv run --no-sync ty check`

Run: `git status --short --untracked-files=all`

Expected: all checks pass; only the ignored local `.env` may exist outside Git; no unexplained tracked or untracked files remain.

- [ ] **Step 5: Hand off without integrating**

Report exact verification evidence, remind the user to rotate and fill the local DeepSeek key, enable GitHub secret scanning/push protection/private vulnerability reporting, add branch protection on `main`, then let the user merge and push. Do not create a remote, merge, push, or change repository settings.

## Self-Review

- Spec coverage: every chosen artifact, secret boundary, license declaration, CI check, dependency update, clean-build check, and external-action boundary has an owning task.
- Type/interface consistency: the only executable repository interface is `tests/test_release_readiness.py`; Task 2 extends Task 1 rather than creating competing checks.
- Review Focus: each of the five high-risk release failures has an explicit automated or clean-archive test.
- Proportion: implementation details are limited to exact public contracts and immutable action pins; product behavior remains untouched.
