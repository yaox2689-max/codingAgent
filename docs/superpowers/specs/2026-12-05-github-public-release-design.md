# GitHub Public Release Design

## Intent

Prepare the existing Windows-first DeepSeek CLI Coding Agent for a public GitHub
repository. An unfamiliar contributor must be able to install, run, test, and report
security issues without receiving private configuration or relying on maintainer-only
knowledge. The user will merge to `main` and publish; this work does neither.

## Audit Baseline

- Gitleaks 8.30.1 found zero secrets across all refs/reflog, the publishable HEAD tree,
  and 19 blobs reachable only from local unreachable objects.
- No suspicious credential filenames have ever been tracked.
- Runtime dependencies declare Apache-2.0 or MIT licenses.
- `pytest`, Ruff, ty, wheel, and sdist verification pass before release preparation.
- Because a DeepSeek key may have appeared outside Git (chat or local environment), the
  maintainer should rotate it before making the repository public.

## Chosen Approach

Use the minimal public-repository package, not a PyPI release platform:

1. Keep real values only in a local ignored `.env`; commit `.env.example` with empty
   placeholders. Do not add a dotenv runtime dependency. Development commands load the
   file explicitly with uv's native `--env-file .env` option.
2. License the project under Apache-2.0 with `Coding Agent contributors` as the
   non-personal copyright holder. Keep `LICENSE`, `pyproject.toml`, and README metadata
   consistent.
3. Add concise contribution and vulnerability-reporting instructions, an EditorConfig,
   Windows GitHub Actions CI, and Dependabot configuration.
4. Update README instructions so a clean clone and an unrelated target workspace both
   use copy-pasteable commands without exposing a key.

The rejected alternatives are a full PyPI/OIDC/docs-site release pipeline (premature for
the MVP) and a private-backup-only repository (does not meet public reuse expectations).

## Files and Behavior

- `.gitignore` ignores `.env` and private variants while allowing `.env.example`.
- `.env.example` contains `DEEPSEEK_API_KEY=` and no real value. A local ignored `.env`
  may be created with the same empty field for the maintainer to fill.
- `LICENSE` contains the complete Apache License 2.0 text; `pyproject.toml` uses the SPDX
  expression `Apache-2.0`; README names the same license.
- `SECURITY.md` directs private reports to GitHub Private Vulnerability Reporting and
  explicitly says not to open public issues containing secrets.
- `CONTRIBUTING.md` documents uv setup, the required checks, branch/PR expectations, and
  the no-secret rule.
- `.editorconfig` standardizes UTF-8, LF, final newlines, and four-space Python/YAML
  indentation without reformatting the existing project.
- `.github/workflows/ci.yml` runs locked uv sync, pytest, Ruff, ty, and build on supported
  Windows/Python combinations. Actions use full commit SHA pins and least-privilege
  permissions.
- `.github/dependabot.yml` monitors Python and GitHub Actions dependencies weekly with
  grouped updates.

## Verification

- Secret scan the complete history and final tree with 100% redaction.
- Run `uv run --no-sync pytest -q`, `uv run --no-sync ruff check .`, and
  `uv run --no-sync ty check`.
- Run `uv build` and validate that wheel/sdist contain no `.env` or private artifacts.
- Extract a clean `git archive HEAD` after implementation and follow README setup/help
  commands from the archive.
- Confirm `git status --short` contains only intentional release-preparation files.

## Non-Goals

- No PyPI publishing, release automation, hosted API documentation, coverage gate,
  pre-commit framework, multi-platform support, or GitHub repository-setting changes.
- No merge to `main`, remote creation, push, visibility switch, or branch-protection
  configuration; the user owns those external actions.
