import argparse
import asyncio
import sys
from collections.abc import Sequence
from typing import NoReturn


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="coding-agent")
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser("run", help="Run a coding task")
    run.add_argument("prompt", nargs="?", help="Coding task to run")
    run.add_argument("--auto", action="store_true", help="Enable automatic approvals")
    run.add_argument("--model", help="DeepSeek model to use")
    run.add_argument("--max-steps", type=int, help="Maximum number of model steps")

    review = commands.add_parser("review", help="Review changes in the Git repository")
    scope = review.add_mutually_exclusive_group()
    scope.add_argument("--staged", action="store_true", help="Review staged changes")
    scope.add_argument(
        "--base", metavar="REF", help="Review commits from the merge base"
    )

    return parser


async def async_main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    print(f"The {args.command} command is not implemented yet.", file=sys.stderr)
    return 1


def main() -> NoReturn:
    raise SystemExit(asyncio.run(async_main()))
