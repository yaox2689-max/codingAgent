# Launch Coding Agent in a project folder

The user wants the installed CLI to open an interactive coding session from any
project directory, like their existing terminal coding tools. The current command
is only available inside the source repository's virtual environment, defaults to
a required subcommand, and relies on explicitly loading that repository's `.env`.

Use a user-level `uv tool install --editable` installation. This keeps the agent's
dependencies in its own environment while using the caller's current directory as
the workspace. A per-project dependency would require installation in every target
project; `uv run --project` would keep exposing the development checkout in daily
use. The global tool matches the requested workflow.

Bare `coding-agent`, a quoted task, and top-level chat options enter `chat`.
Existing named subcommands and root help stay available. Startup displays the
workspace, provider/model and session identifier.

Add `coding-agent configure` for a single personal provider profile. Interactive
configuration uses hidden key input; `--from-env` explicitly imports current
environment values. Store the profile atomically under the user's application
configuration directory, separate from project files. The key is local plaintext,
as with the existing `.env`, and is never displayed. Environment values override
saved values. Provider-specific saved model, endpoint and credentials only apply
to that provider. Existing resume connection selection remains intact.

No project `.env` is implicitly executed or imported. Project instructions,
permissions, checkpoints and sessions continue to use the caller's workspace.
Offline evaluation remains a development verification command.

Verify a default interactive session from an unrelated directory, personal
configuration precedence and privacy, missing/corrupt config errors, resume and
explicit commands, then install the tool and check the real executable outside
the source directory. Live model access to the user's project is outside this
verification.
