import subprocess

import pytest

from coding_agent.cli import async_main, build_parser


def test_run_accepts_prompt_and_options():
    args = build_parser().parse_args(
        [
            "run",
            "Add a test",
            "--auto",
            "--model",
            "deepseek-v4-pro",
            "--max-steps",
            "5",
        ]
    )

    assert args.command == "run"
    assert args.prompt == "Add a test"
    assert args.auto is True
    assert args.model == "deepseek-v4-pro"
    assert args.max_steps == 5


def test_run_accepts_no_prompt():
    args = build_parser().parse_args(["run"])

    assert args.prompt is None


@pytest.mark.parametrize(
    ("options", "staged", "base"),
    [
        ([], False, None),
        (["--staged"], True, None),
        (["--base", "main"], False, "main"),
    ],
)
def test_review_accepts_diff_scope(options, staged, base):
    args = build_parser().parse_args(["review", *options])

    assert args.command == "review"
    assert args.staged is staged
    assert args.base == base


def test_review_rejects_conflicting_diff_scopes():
    with pytest.raises(SystemExit) as exit_info:
        build_parser().parse_args(["review", "--staged", "--base", "main"])

    assert exit_info.value.code == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["run", "review"])
async def test_unimplemented_command_reports_failure(command, capsys):
    assert await async_main([command]) != 0
    assert command in capsys.readouterr().err


def test_installed_console_script_displays_help():
    result = subprocess.run(
        ["coding-agent", "--help"], capture_output=True, text=True, check=False
    )

    assert result.returncode == 0
    assert "{run,review}" in result.stdout
