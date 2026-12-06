import re

import pytest

from coding_agent.context import initial_messages, truncate_for_model


def test_initial_messages_keep_workspace_context_before_the_task():
    assert initial_messages(
        "System instructions", "Workspace: example", "Fix the bug"
    ) == [
        {"role": "system", "content": "System instructions"},
        {"role": "user", "content": "Workspace: example"},
        {"role": "user", "content": "Fix the bug"},
    ]


def test_truncation_keeps_both_ends_and_reports_omitted_characters():
    source = "HEAD" + "界" * 110 + "TAIL"
    output, truncated = truncate_for_model(source, 57, head_ratio=0.7)

    assert truncated
    assert len(output) <= 57
    head, marker, tail = output.split("\n")
    assert head.startswith("HEAD") and tail.endswith("TAIL")
    assert len(head) > len(tail)
    match = re.search(r"(\d+) characters omitted", marker)
    assert match is not None
    assert int(match.group(1)) == len(source) - len(head) - len(tail)


def test_text_at_the_limit_is_unchanged():
    assert truncate_for_model("界面", 2) == ("界面", False)


@pytest.mark.parametrize("limit", [0, 1, 5, 30])
def test_small_limits_still_bound_the_result(limit):
    output, truncated = truncate_for_model("abcdefghij" * 10, limit)
    assert len(output) <= limit
    assert truncated
    if limit:
        assert "…" in output


def test_head_only_budget_does_not_duplicate_the_source_as_tail():
    output, truncated = truncate_for_model(
        "head" + "x" * 100 + "tail", 60, head_ratio=1
    )
    assert truncated
    assert len(output) <= 60
    assert output.startswith("head")
    assert "tail" not in output
