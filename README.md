# Coding Agent

A Windows-first CLI coding agent for DeepSeek. This initial package provides
command parsing and help. Both commands currently report a pending implementation.

## Local setup

Install Python 3.12 or later and uv, then run:

```powershell
uv sync --all-groups
uv run coding-agent --help
uv run coding-agent run --help
uv run coding-agent review --help
```

Run the development checks with `uv run pytest` and `uv run ruff check .`.
