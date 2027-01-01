from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from agent_orc.assignment import (
    UNASSIGNED_ISSUE,
    IssueListError,
    IssueNode,
    IssueOwnership,
    SubIssue,
    eligible_issues,
    list_issue_candidates,
    parse_issue_list,
    parse_issue_numbers,
    render_agent_prompt,
)


def test_render_agent_prompt() -> None:
    text = render_agent_prompt("id={parallel_id} issue={issue}", parallel_id=2, issue="9")
    assert text == "id=2 issue=9"
    assert UNASSIGNED_ISSUE == "none"


def test_parse_issue_numbers() -> None:
    assert parse_issue_numbers('[{"number": 12}, {"number": 4}]') == [12, 4]


@pytest.mark.parametrize(
    "raw",
    ["", "nope", '{"number": 1}', "[{}]", '[{"number": 0}]', '[{"number": true}]'],
)
def test_parse_issue_numbers_rejects(raw: str) -> None:
    with pytest.raises(IssueListError):
        parse_issue_numbers(raw)


def test_parse_issue_list_sub_issues() -> None:
    raw = json.dumps(
        [
            {
                "number": 12,
                "sub_issues": [{"number": 13, "state": "CLOSED"}, {"number": 14, "state": "open"}],
            },
            {"number": 14, "sub_issues": []},
            {"number": 15, "sub_issues": None},
        ]
    )
    assert parse_issue_list(raw) == [
        IssueNode(12, (SubIssue(13, closed=True), SubIssue(14, closed=False))),
        IssueNode(14),
        IssueNode(15),
    ]


@pytest.mark.parametrize(
    "sub_issues",
    [
        {"number": 13},
        [13],
        [{"number": 13}],
        [{"state": "open"}],
        [{"number": 13, "state": "merged"}],
        [{"number": 13, "state": 1}],
        [{"number": 0, "state": "open"}],
    ],
)
def test_parse_issue_list_rejects_bad_sub_issues(sub_issues: object) -> None:
    with pytest.raises(IssueListError):
        parse_issue_list(json.dumps([{"number": 12, "sub_issues": sub_issues}]))


def test_eligible_issues_plain_leaves_keep_order() -> None:
    result = eligible_issues([IssueNode(5), IssueNode(3), IssueNode(9)])
    assert result.numbers == [5, 3, 9]
    assert result.roles == {}


def test_eligible_issues_drops_parent_with_open_sub_issue(caplog: pytest.LogCaptureFixture) -> None:
    nodes = [
        IssueNode(12, (SubIssue(13, closed=True), SubIssue(14, closed=False))),
        IssueNode(14),
        IssueNode(15),
    ]
    with caplog.at_level(logging.INFO, logger="agent_orc.assignment"):
        result = eligible_issues(nodes, owner="review#1")
    assert result.numbers == [14, 15]
    assert result.roles == {14: "sub-issue of #12"}
    assert "review#1: dropped issue 12 (parent): open sub-issues #14" in caplog.text
    assert "kept issue 14 (sub-issue of #12, parent blocked): leaf" in caplog.text


def test_eligible_issues_keeps_parent_when_all_sub_issues_closed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    nodes = [IssueNode(12, (SubIssue(13, closed=True), SubIssue(14, closed=True))), IssueNode(15)]
    with caplog.at_level(logging.INFO, logger="agent_orc.assignment"):
        result = eligible_issues(nodes)
    assert result.numbers == [12, 15]
    assert result.roles == {12: "parent; all 2 sub-issues closed"}
    assert "kept issue 12 (parent; all 2 sub-issues closed)" in caplog.text


def test_list_issue_candidates(tmp_path: Path) -> None:
    payload = json.dumps(
        [{"number": 2, "sub_issues": [{"number": 3, "state": "OPEN"}]}, {"number": 3}]
    )
    result = list_issue_candidates(["python3", "-c", f"print({payload!r})"], cwd=tmp_path)
    assert result.numbers == [3]


def test_list_issue_candidates_nonzero(tmp_path: Path) -> None:
    with pytest.raises(IssueListError):
        list_issue_candidates(["python3", "-c", "raise SystemExit(1)"], cwd=tmp_path)


def test_list_issue_candidates_missing_command(tmp_path: Path) -> None:
    with pytest.raises(IssueListError, match="not found"):
        list_issue_candidates(["definitely-not-a-command-xyz"], cwd=tmp_path)


@pytest.mark.asyncio
async def test_claim_logs_role_for_claims_and_skips(caplog: pytest.LogCaptureFixture) -> None:
    table = IssueOwnership()
    roles = {14: "sub-issue of #12"}
    with caplog.at_level(logging.INFO, logger="agent_orc.assignment"):
        assert await table.claim("review#1", [14, 15], roles) == 14
        assert await table.claim("review#2", [14, 15], roles) == 15
    assert "claimed issue 14 (sub-issue of #12) for review#1" in caplog.text
    assert "skipped issue 14 (sub-issue of #12) for review#2: owned by review#1" in caplog.text
    assert "claimed issue 15 for review#2" in caplog.text


@pytest.mark.asyncio
async def test_claim_first_free_in_list_order_then_release() -> None:
    table = IssueOwnership()
    first = await table.claim("review#1", [12, 4, 4])
    second = await table.claim("review#2", [12, 4])
    blocked = await table.claim("refine#1", [4, 12])
    assert first == 12
    assert second == 4
    assert blocked is None
    await table.release("review#1")
    assert await table.claim("refine#1", [12, 4]) == 12
    await table.release("nobody")


@pytest.mark.asyncio
async def test_claim_number_takes_specific_issue() -> None:
    table = IssueOwnership()
    assert await table.claim_number("review#1", 12) is True
    assert await table.claim_number("review#2", 12) is False
    assert await table.claim("review#2", [12, 4]) == 4
    await table.release("review#1")
    assert await table.claim_number("review#1", 12) is True
