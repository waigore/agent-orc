"""In-memory issue ownership for parallel slots of one daemon process."""

from __future__ import annotations

import asyncio
import json
import logging
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger("agent_orc.assignment")

UNASSIGNED_ISSUE = "none"


class IssueListError(Exception):
    """issues.command failed or printed something other than issue numbers."""


@dataclass(frozen=True)
class SubIssue:
    number: int
    closed: bool


@dataclass(frozen=True)
class IssueNode:
    """One entry from issues.command; ``sub_issues`` are its direct GitHub sub-issues."""

    number: int
    sub_issues: tuple[SubIssue, ...] = ()


@dataclass(frozen=True)
class IssueCandidates:
    """Claimable issue numbers in list order, plus a role note for parents and sub-issues."""

    numbers: list[int]
    roles: dict[int, str] = field(default_factory=dict)


class IssueOwnership:
    """Daemon-wide map from issue number to the slot that currently owns it."""

    def __init__(self) -> None:
        self._owners: dict[int, str] = {}
        self._lock = asyncio.Lock()

    async def claim(
        self,
        owner: str,
        candidates: list[int],
        roles: Mapping[int, str] | None = None,
    ) -> int | None:
        """Assign the first free candidate in list order. None if all are taken.

        Callers pass candidates already ordered (e.g. priority then number).
        Duplicates in the list are skipped after the first occurrence.
        ``roles`` notes parents and sub-issues so their claims and skips are logged.
        """
        roles = roles or {}
        async with self._lock:
            seen: set[int] = set()
            for number in candidates:
                if number in seen:
                    continue
                seen.add(number)
                holder = self._owners.get(number)
                if holder is None:
                    self._owners[number] = owner
                    role = roles.get(number)
                    if role:
                        logger.info("claimed issue %s (%s) for %s", number, role, owner)
                    else:
                        logger.info("claimed issue %s for %s", number, owner)
                    return number
                if number in roles:
                    logger.info(
                        "skipped issue %s (%s) for %s: owned by %s",
                        number,
                        roles[number],
                        owner,
                        holder,
                    )
            return None

    async def claim_number(
        self,
        owner: str,
        number: int,
        roles: Mapping[int, str] | None = None,
    ) -> bool:
        """Claim one specific issue. False when another slot already owns it."""
        roles = roles or {}
        async with self._lock:
            holder = self._owners.get(number)
            if holder is None or holder == owner:
                self._owners[number] = owner
                role = roles.get(number)
                if role:
                    logger.info("claimed issue %s (%s) for %s", number, role, owner)
                else:
                    logger.info("claimed issue %s for %s", number, owner)
                return True
            if number in roles:
                logger.info(
                    "skipped issue %s (%s) for %s: owned by %s",
                    number,
                    roles[number],
                    owner,
                    holder,
                )
            else:
                logger.info(
                    "skipped issue %s for %s: owned by %s",
                    number,
                    owner,
                    holder,
                )
            return False

    async def release(self, owner: str) -> None:
        """Drop every issue owned by this slot. Safe when the slot owns nothing."""
        async with self._lock:
            released = [n for n, who in self._owners.items() if who == owner]
            for number in released:
                del self._owners[number]
                logger.info("released issue %s from %s", number, owner)


def render_agent_prompt(prompt: str, *, parallel_id: int, issue: str) -> str:
    """Fill {parallel_id} and {issue}. Unassigned work uses issue 'none'."""
    return prompt.replace("{parallel_id}", str(parallel_id)).replace("{issue}", issue)


def _parse_number(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise IssueListError(f"invalid issue number: {value!r}")
    return value


def _parse_sub_issues(number: int, raw: Any) -> tuple[SubIssue, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise IssueListError(f"issue {number}: sub_issues must be a list")
    subs: list[SubIssue] = []
    for item in raw:
        if not isinstance(item, dict) or "number" not in item or "state" not in item:
            raise IssueListError(f"issue {number}: each sub-issue needs number and state")
        state = item["state"]
        if not isinstance(state, str) or state.lower() not in ("open", "closed"):
            raise IssueListError(f"issue {number}: invalid sub-issue state: {state!r}")
        subs.append(
            SubIssue(number=_parse_number(item["number"]), closed=state.lower() == "closed")
        )
    return tuple(subs)


def parse_issue_list(stdout: str) -> list[IssueNode]:
    """Parse issues.command output: a JSON array of {number, optional sub_issues}."""
    text = stdout.strip()
    if not text:
        raise IssueListError("issues command printed no JSON")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise IssueListError("issues command did not print JSON") from exc
    if not isinstance(data, list):
        raise IssueListError("issues command must print a JSON array")
    nodes: list[IssueNode] = []
    for item in data:
        if not isinstance(item, dict) or "number" not in item:
            raise IssueListError("each issue must be an object with number")
        number = _parse_number(item["number"])
        nodes.append(
            IssueNode(number=number, sub_issues=_parse_sub_issues(number, item.get("sub_issues")))
        )
    return nodes


def parse_issue_numbers(stdout: str) -> list[int]:
    """Parse `gh issue list --json number` output: a JSON array of {number}."""
    return [node.number for node in parse_issue_list(stdout)]


def eligible_issues(nodes: list[IssueNode], *, owner: str = "") -> IssueCandidates:
    """Drop parents with any open direct sub-issue; keep leaves and fully closed parents.

    Every parent, and every listed sub-issue of a listed parent, gets a logged keep/drop decision.
    """
    prefix = f"{owner}: " if owner else ""
    parent_of: dict[int, int] = {}
    for node in nodes:
        for sub in node.sub_issues:
            parent_of.setdefault(sub.number, node.number)

    numbers: list[int] = []
    roles: dict[int, str] = {}
    blocked_parents: set[int] = set()
    for node in nodes:
        if not node.sub_issues:
            continue
        open_subs = [s.number for s in node.sub_issues if not s.closed]
        if open_subs:
            blocked_parents.add(node.number)
            logger.info(
                "%sdropped issue %s (parent): open sub-issues %s",
                prefix,
                node.number,
                ", ".join(f"#{n}" for n in open_subs),
            )
        else:
            roles[node.number] = f"parent; all {len(node.sub_issues)} sub-issues closed"
            logger.info("%skept issue %s (%s)", prefix, node.number, roles[node.number])

    for node in nodes:
        if node.number in blocked_parents:
            continue
        if not node.sub_issues and node.number in parent_of:
            parent = parent_of[node.number]
            state = "blocked" if parent in blocked_parents else "eligible"
            roles[node.number] = f"sub-issue of #{parent}"
            logger.info(
                "%skept issue %s (sub-issue of #%s, parent %s): leaf",
                prefix,
                node.number,
                parent,
                state,
            )
        numbers.append(node.number)
    return IssueCandidates(numbers=numbers, roles=roles)


def list_issue_candidates(command: list[str], *, cwd: Path, owner: str = "") -> IssueCandidates:
    """Run issues.command, build the sub-issue graph, and return the claimable issues."""
    try:
        completed = subprocess.run(
            command,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError as exc:
        raise IssueListError(f"issues command not found: {command[0]}") from exc
    if completed.returncode != 0:
        detail = completed.stderr.strip() or completed.stdout.strip()
        raise IssueListError(detail or f"issues command exited {completed.returncode}")
    return eligible_issues(parse_issue_list(completed.stdout), owner=owner)
