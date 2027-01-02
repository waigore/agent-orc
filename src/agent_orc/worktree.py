"""Git worktree create/delete and pull on the orchestrator checkout."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger("agent_orc.worktree")

_STAMP_RE = re.compile(r"^\d{8}T\d{12}Z$")
_TRAILING_STAMP_RE = re.compile(r"-(\d{8}T\d{12}Z)$")
_RESUME_META_SUFFIX = ".orc-resume.json"
RESUME_META_SUFFIX = _RESUME_META_SUFFIX


class WorktreeError(Exception):
    """Git worktree operation failed."""


@dataclass
class WorktreeSession:
    path: Path
    branch: str
    repo_root: Path
    preserve_unfinished: bool = False
    ignore_patterns: tuple[str, ...] = ()


@dataclass
class WorktreeInfo:
    """Inspection summary for one worktree directory under worktrees_dir."""

    name: str
    path: Path
    branch: str
    active: bool
    issue: str | None
    dirty_files: int
    untracked_files: int
    commits_ahead: int
    has_unfinished_work: bool
    last_activity_at: str
    age_seconds: float

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "name": self.name,
            "path": str(self.path),
            "branch": self.branch,
            "active": self.active,
            "issue": self.issue,
            "dirty_files": self.dirty_files,
            "untracked_files": self.untracked_files,
            "commits_ahead": self.commits_ahead,
            "has_unfinished_work": self.has_unfinished_work,
            "last_activity_at": self.last_activity_at,
            "age_seconds": self.age_seconds,
        }
        return data


def _run_git(
    args: list[str],
    *,
    cwd: Path,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    completed = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
    )
    if check and completed.returncode != 0:
        raise WorktreeError(
            f"git {' '.join(args)} failed: {completed.stderr.strip() or completed.stdout}"
        )
    return completed


def pull_repo(repo_root: Path, branch: str) -> None:
    logger.info("pulling %s on %s", branch, repo_root)
    _run_git(["fetch", "origin", branch], cwd=repo_root, check=False)
    _run_git(["pull", "--ff-only", "origin", branch], cwd=repo_root, check=False)


def create_worktree(
    repo_root: Path,
    worktrees_dir: Path,
    agent_name: str,
    *,
    base_branch: str = "main",
) -> WorktreeSession:
    worktrees_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    safe = agent_name.replace("/", "-")
    branch = f"orc/{safe}/{stamp}"
    path = worktrees_dir / f"{safe}-{stamp}"
    if path.exists():
        raise WorktreeError(f"worktree path already exists: {path}")
    _run_git(
        ["worktree", "add", "-b", branch, str(path), base_branch],
        cwd=repo_root,
    )
    logger.info("created worktree %s (branch %s)", path, branch)
    return WorktreeSession(path=path, branch=branch, repo_root=repo_root)


def resume_meta_path(session: WorktreeSession) -> Path:
    """Sidecar beside the worktree so resume metadata does not dirty git status."""
    return session.path.parent / f"{session.path.name}{_RESUME_META_SUFFIX}"


def write_resume_issue(
    session: WorktreeSession,
    issue: str,
    *,
    updated_at: datetime | None = None,
) -> None:
    path = resume_meta_path(session)
    ts = updated_at or datetime.now(UTC)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)
    payload = {"issue": issue, "updated_at": ts.isoformat()}
    path.write_text(json.dumps(payload) + "\n", encoding="utf-8")


def _read_resume_meta(session: WorktreeSession) -> dict[str, object] | None:
    path = resume_meta_path(session)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    return data


def read_resume_issue(session: WorktreeSession) -> str | None:
    data = _read_resume_meta(session)
    if data is None:
        return None
    issue = data.get("issue")
    if not isinstance(issue, str) or not issue:
        return None
    return issue


def read_resume_updated_at(session: WorktreeSession) -> datetime | None:
    data = _read_resume_meta(session)
    if data is None:
        return None
    raw = data.get("updated_at")
    if not isinstance(raw, str) or not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed


def touch_resume_meta(
    session: WorktreeSession,
    *,
    updated_at: datetime | None = None,
) -> None:
    issue = read_resume_issue(session) or "none"
    write_resume_issue(session, issue, updated_at=updated_at)


def worktree_last_activity(session: WorktreeSession) -> datetime:
    recorded = read_resume_updated_at(session)
    if recorded is not None:
        return recorded
    match = _TRAILING_STAMP_RE.search(session.path.name)
    if match:
        return datetime.strptime(match.group(1), "%Y%m%dT%H%M%S%fZ").replace(tzinfo=UTC)
    return datetime.fromtimestamp(session.path.stat().st_mtime, tz=UTC)


def worktree_current_branch(path: Path) -> str:
    top = _run_git(["rev-parse", "--show-toplevel"], cwd=path, check=False)
    if top.returncode != 0 or Path(top.stdout.strip()).resolve() != path.resolve():
        return ""
    completed = _run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=path, check=False)
    if completed.returncode != 0:
        return ""
    branch = completed.stdout.strip()
    if not branch or branch == "HEAD":
        return ""
    return branch


def _delete_resume_meta(session: WorktreeSession) -> None:
    path = resume_meta_path(session)
    try:
        path.unlink(missing_ok=True)
    except OSError:
        logger.warning("failed to remove resume metadata %s", path)


def _strip_dot_slash(pattern: str) -> str:
    pat = pattern.strip()
    while pat.startswith("./"):
        pat = pat[2:]
    return pat


def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    pat = _strip_dot_slash(pattern)
    if pat.endswith("/"):
        pat = f"{pat}**"
    out: list[str] = ["^"]
    i = 0
    n = len(pat)
    while i < n:
        ch = pat[i]
        if ch == "*":
            if i + 1 < n and pat[i + 1] == "*":
                if i + 2 < n and pat[i + 2] == "/":
                    out.append("(?:.*/)?")
                    i += 3
                else:
                    out.append(".*")
                    i += 2
            else:
                out.append("[^/]*")
                i += 1
        elif ch == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(ch))
            i += 1
    out.append("$")
    return re.compile("".join(out))


def _path_matches_pattern(rel_path: str, pattern: str) -> bool:
    rel = rel_path.strip("/")
    pat = _strip_dot_slash(pattern)
    if not pat:
        return False
    regex = _glob_to_regex(pat)
    if "/" not in pat:
        return bool(regex.match(rel.rsplit("/", 1)[-1]) or regex.match(rel))
    return bool(regex.match(rel))


def path_is_ignored(rel_path: str, ignore_patterns: Sequence[str]) -> bool:
    """Return True when rel_path matches any configured ignore glob."""
    return any(_path_matches_pattern(rel_path, pat) for pat in ignore_patterns)


def worktree_has_unfinished_work(
    session: WorktreeSession,
    *,
    ignore_patterns: Sequence[str] | None = None,
) -> bool:
    """True when the worktree has uncommitted files or commits not yet on a remote/base."""
    path = session.path
    if not path.exists():
        return False
    patterns = tuple(ignore_patterns) if ignore_patterns is not None else session.ignore_patterns
    status = _run_git(["status", "--porcelain", "-uall", "-z"], cwd=path, check=False)
    if status.returncode != 0:
        return True
    entries = status.stdout.split("\0")
    i = 0
    while i < len(entries):
        entry = entries[i]
        i += 1
        if not entry:
            continue
        if len(entry) < 4:
            return True
        xy = entry[:2]
        rel = entry[3:]
        paths_to_check = [rel]
        if ("R" in xy or "C" in xy) and i < len(entries):
            orig_rel = entries[i]
            i += 1
            if orig_rel:
                paths_to_check.append(orig_rel)
        if any(not path_is_ignored(p, patterns) for p in paths_to_check):
            return True
    remotes = _run_git(["remote"], cwd=path, check=False)
    if remotes.returncode != 0:
        return True
    if remotes.stdout.strip():
        unpushed = _run_git(
            ["log", "--oneline", "HEAD", "--not", "--remotes"],
            cwd=path,
            check=False,
        )
        if unpushed.returncode != 0:
            return True
        return bool(unpushed.stdout.strip())
    base = _run_git(["rev-parse", "HEAD"], cwd=session.repo_root, check=False)
    if base.returncode != 0 or not base.stdout.strip():
        return True
    ahead = _run_git(
        ["log", "--oneline", "HEAD", "--not", base.stdout.strip()],
        cwd=path,
        check=False,
    )
    if ahead.returncode != 0:
        return True
    return bool(ahead.stdout.strip())


def _existing_slot_session(
    path: Path,
    *,
    prefix: str,
    safe: str,
    repo_root: Path,
) -> WorktreeSession | None:
    stamp = path.name[len(prefix) :]
    if not _STAMP_RE.fullmatch(stamp):
        return None
    top = _run_git(["rev-parse", "--show-toplevel"], cwd=path, check=False)
    if top.returncode != 0:
        return None
    if Path(top.stdout.strip()).resolve() != path.resolve():
        return None
    return WorktreeSession(
        path=path,
        branch=f"orc/{safe}/{stamp}",
        repo_root=repo_root,
        preserve_unfinished=True,
    )


def find_resumable_worktree(
    worktrees_dir: Path,
    worktree_key: str,
    repo_root: Path,
    *,
    max_age_seconds: float | None = None,
    now: datetime | None = None,
    ignore_patterns: Sequence[str] | None = None,
) -> WorktreeSession | None:
    """Return the newest unfinished worktree for this slot, if one still exists."""
    if not worktrees_dir.is_dir():
        return None
    safe = worktree_key.replace("/", "-")
    prefix = f"{safe}-"
    candidates = sorted(
        (
            path
            for path in worktrees_dir.iterdir()
            if path.is_dir() and path.name.startswith(prefix)
        ),
        key=lambda path: path.name,
        reverse=True,
    )
    ref_now = now or datetime.now(UTC)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=UTC)
    patterns = tuple(ignore_patterns or ())
    for path in candidates:
        session = _existing_slot_session(path, prefix=prefix, safe=safe, repo_root=repo_root)
        if session is None:
            continue
        session.ignore_patterns = patterns
        if worktree_has_unfinished_work(session):
            if max_age_seconds is not None and max_age_seconds > 0:
                age = (ref_now - worktree_last_activity(session)).total_seconds()
                if age > max_age_seconds:
                    logger.info(
                        "discarding expired worktree %s (age %.0fs > %.0fs)",
                        session.path,
                        age,
                        max_age_seconds,
                    )
                    delete_worktree(session)
                    continue
            return session
    return None


def _iso_utc(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _status_counts(path: Path, patterns: tuple[str, ...]) -> tuple[int, int]:
    if not path.exists():
        return 0, 0
    status = _run_git(["status", "--porcelain", "-uall", "-z"], cwd=path, check=False)
    if status.returncode != 0:
        return 0, 0
    entries = status.stdout.split("\0")
    dirty = 0
    untracked = 0
    i = 0
    while i < len(entries):
        entry = entries[i]
        i += 1
        if not entry or len(entry) < 4:
            continue
        xy = entry[:2]
        rel = entry[3:]
        paths_to_check = [rel]
        if ("R" in xy or "C" in xy) and i < len(entries):
            original = entries[i]
            i += 1
            if original:
                paths_to_check.append(original)
        if patterns and all(path_is_ignored(p, patterns) for p in paths_to_check):
            continue
        if xy == "??":
            untracked += 1
        else:
            dirty += 1
    return dirty, untracked


def _commits_ahead(session: WorktreeSession) -> int:
    path = session.path
    remotes = _run_git(["remote"], cwd=path, check=False)
    if remotes.returncode != 0:
        return 0
    args = ["log", "--oneline", "HEAD"]
    if remotes.stdout.strip():
        args += ["--not", "--remotes"]
    else:
        base = _run_git(["rev-parse", "HEAD"], cwd=session.repo_root, check=False)
        if base.returncode != 0 or not base.stdout.strip():
            return 0
        args += ["--not", base.stdout.strip()]
    completed = _run_git(args, cwd=path, check=False)
    if completed.returncode != 0:
        return 0
    return len([line for line in completed.stdout.splitlines() if line.strip()])


def inspect_worktrees(
    worktrees_dir: Path,
    repo_root: Path,
    *,
    active_paths: Iterable[Path] | None = None,
    ignore_patterns: Sequence[str] = (),
    now: datetime | None = None,
) -> list[WorktreeInfo]:
    """Summarize worktrees under worktrees_dir, newest activity first."""
    worktrees_dir = Path(worktrees_dir)
    if not worktrees_dir.is_dir():
        return []
    active: set[Path] = set()
    for raw in active_paths or ():
        try:
            active.add(Path(raw).resolve())
        except OSError:
            continue
    ref_now = now or datetime.now(UTC)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=UTC)
    patterns = tuple(ignore_patterns or ())
    infos: list[WorktreeInfo] = []
    for path in sorted(child for child in worktrees_dir.iterdir() if child.is_dir()):
        branch = worktree_current_branch(path)
        session = WorktreeSession(
            path=path,
            branch=branch,
            repo_root=repo_root,
            ignore_patterns=patterns,
        )
        issue = read_resume_issue(session)
        dirty, untracked = _status_counts(path, patterns)
        ahead = _commits_ahead(session)
        try:
            last_activity = worktree_last_activity(session)
        except OSError:
            last_activity = ref_now
        age = max(0.0, (ref_now - last_activity).total_seconds())
        infos.append(
            WorktreeInfo(
                name=path.name,
                path=path,
                branch=branch,
                active=path.resolve() in active,
                issue=issue,
                dirty_files=dirty,
                untracked_files=untracked,
                commits_ahead=ahead,
                has_unfinished_work=worktree_has_unfinished_work(session),
                last_activity_at=_iso_utc(last_activity),
                age_seconds=age,
            )
        )
    infos.sort(key=lambda info: info.age_seconds)
    return infos


def delete_worktree(session: WorktreeSession | None) -> None:
    if session is None:
        return
    path = session.path
    repo_root = session.repo_root
    branch = session.branch
    if path.exists():
        completed = _run_git(
            ["worktree", "remove", "--force", str(path)],
            cwd=repo_root,
            check=False,
        )
        if completed.returncode != 0 and path.exists():
            shutil.rmtree(path, ignore_errors=True)
            _run_git(["worktree", "prune"], cwd=repo_root, check=False)
    if branch:
        _run_git(["branch", "-D", branch], cwd=repo_root, check=False)
    _delete_resume_meta(session)
    logger.info("deleted worktree %s (branch %s)", path, branch)


def worktree_fingerprint(
    workdir: Path,
    *,
    ignore_patterns: Sequence[str] | None = None,
) -> str | None:
    """Hash HEAD, diff vs HEAD, and non-ignored untracked file contents.

    Returns None if git cannot inspect the worktree so callers fail open.
    """
    patterns = tuple(ignore_patterns or ())
    hasher = hashlib.sha256()
    try:
        head = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(workdir),
            capture_output=True,
            check=True,
        ).stdout
        hasher.update(b"HEAD\0")
        hasher.update(head)

        if not patterns:
            diff = subprocess.run(
                ["git", "diff", "HEAD"],
                cwd=str(workdir),
                capture_output=True,
                check=True,
            ).stdout
        else:
            changed_raw = subprocess.run(
                ["git", "diff", "HEAD", "--name-only", "-z"],
                cwd=str(workdir),
                capture_output=True,
                check=True,
            ).stdout
            changed_paths = sorted(
                os.fsdecode(p)
                for p in changed_raw.split(b"\0")
                if p and not path_is_ignored(os.fsdecode(p), patterns)
            )
            if changed_paths:
                diff = subprocess.run(
                    ["git", "diff", "HEAD", "--", *changed_paths],
                    cwd=str(workdir),
                    capture_output=True,
                    check=True,
                ).stdout
            else:
                diff = b""
        hasher.update(b"\0DIFF\0")
        hasher.update(diff)

        untracked_raw = subprocess.run(
            ["git", "ls-files", "--others", "--exclude-standard", "-z"],
            cwd=str(workdir),
            capture_output=True,
            check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError) as exc:
        logger.warning("worktree fingerprint failed for %s: %s", workdir, exc)
        return None

    paths = sorted(
        p
        for p in untracked_raw.split(b"\0")
        if p and (not patterns or not path_is_ignored(os.fsdecode(p), patterns))
    )
    hasher.update(b"\0UNTRACKED\0")
    for rel_bytes in paths:
        hasher.update(rel_bytes)
        hasher.update(b"\0")
        target = workdir / os.fsdecode(rel_bytes)
        try:
            if target.is_symlink():
                hasher.update(b"L")
                hasher.update(os.fsencode(os.readlink(target)))
            elif target.is_file():
                hasher.update(b"F")
                with target.open("rb") as fh:
                    while chunk := fh.read(65536):
                        hasher.update(chunk)
            else:
                hasher.update(b"O")
        except OSError:
            hasher.update(b"E")
        hasher.update(b"\0")
    return hasher.hexdigest()
