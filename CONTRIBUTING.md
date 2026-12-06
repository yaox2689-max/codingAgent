# Contributing

Thanks for helping improve Coding Agent. Keep changes focused on the current
CLI product and avoid adding platform abstractions before a concrete need
exists.

## Set up the project

1. Install Python 3.12 or newer and [uv](https://docs.astral.sh/uv/).
2. Run `uv sync --locked --all-groups` from the repository root.
3. Copy `.env.example` to `.env` only when a real DeepSeek call is needed.
4. Put the key in the ignored `.env`; never commit or paste it into tests,
   issues, pull requests, screenshots, or logs.

The normal test suite is offline and does not need an API key. Live DeepSeek
tests are opt-in and may incur charges.

## Make and verify a change

Add a focused test for behavior changes and keep unrelated cleanup out of the
same pull request. Before opening a pull request, run:

```powershell
uv run pytest -q
uv run ruff check .
uv run ty check
uv build
```

Explain the user-visible change, important design decisions, and verification
evidence in the pull request. Keep generated files, caches, local environment
files, and credentials out of Git.
