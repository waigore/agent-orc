from __future__ import annotations

import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

from agent_orc.worktree import (
    create_worktree,
    delete_worktree,
    find_resumable_worktree,
    read_resume_issue,
    read_resume_updated_at,
    resume_meta_path,
    touch_resume_meta,
    worktree_current_branch,
    worktree_fingerprint,
    worktree_has_unfinished_work,
    worktree_last_activity,
    write_resume_issue,
)


def test_create_and_delete(temp_git_repo: Path) -> None:
    wt_dir = temp_git_repo / ".orc" / "worktrees"
    session = create_worktree(temp_git_repo, wt_dir, "issue-workflow-review-agent")
    assert session.path.is_dir()
    assert (session.path / "README.md").is_file()
    assert session.branch.startswith("orc/")
    delete_worktree(session)
    assert not session.path.exists()
    # idempotent
    delete_worktree(session)


def test_worktree_fingerprint_tracks_changes_and_ignores_ignored(temp_git_repo: Path) -> None:
    wt_dir = temp_git_repo / ".orc" / "worktrees"
    session = create_worktree(temp_git_repo, wt_dir, "fp-agent")
    try:
        (session.path / ".gitignore").write_text("ignored.log\n", encoding="utf-8")
        subprocess.run(["git", "add", ".gitignore"], cwd=str(session.path), check=True)
        subprocess.run(
            ["git", "commit", "-m", "add gitignore"],
            cwd=str(session.path),
            check=True,
            capture_output=True,
        )

        fp0 = worktree_fingerprint(session.path)
        assert fp0 is not None
        assert worktree_fingerprint(session.path) == fp0

        (session.path / "ignored.log").write_text("noise\n", encoding="utf-8")
        assert worktree_fingerprint(session.path) == fp0

        new_file = session.path / "note.txt"
        new_file.write_text("v1\n", encoding="utf-8")
        fp1 = worktree_fingerprint(session.path)
        assert fp1 is not None and fp1 != fp0

        new_file.write_text("v2\n", encoding="utf-8")
        fp2 = worktree_fingerprint(session.path)
        assert fp2 is not None and fp2 != fp1

        readme = session.path / "README.md"
        readme.write_text(readme.read_text(encoding="utf-8") + "line\n", encoding="utf-8")
        fp3 = worktree_fingerprint(session.path)
        assert fp3 is not None and fp3 != fp2

        subprocess.run(["git", "add", "-A"], cwd=str(session.path), check=True)
        subprocess.run(
            ["git", "commit", "-m", "progress"],
            cwd=str(session.path),
            check=True,
            capture_output=True,
        )
        fp4 = worktree_fingerprint(session.path)
        assert fp4 is not None and fp4 != fp3
    finally:
        delete_worktree(session)


def test_find_resumable_worktree_keeps_dirty_and_local_commits(temp_git_repo: Path) -> None:
    wt_dir = temp_git_repo / ".orc" / "worktrees"
    session = create_worktree(temp_git_repo, wt_dir, "hourly-fix-tests-fix-tests-agent-1")
    assert (
        find_resumable_worktree(wt_dir, "hourly-fix-tests-fix-tests-agent-1", temp_git_repo) is None
    )
    (session.path / "WIP.txt").write_text("keep\n", encoding="utf-8")
    assert worktree_has_unfinished_work(session)
    write_resume_issue(session, "12")
    found = find_resumable_worktree(wt_dir, "hourly-fix-tests-fix-tests-agent-1", temp_git_repo)
    assert found is not None
    assert found.path == session.path
    assert read_resume_issue(found) == "12"
    (session.path / "WIP.txt").unlink()
    (session.path / "README.md").write_text("progress\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=str(session.path), check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "local progress"],
        cwd=str(session.path),
        check=True,
        capture_output=True,
    )
    assert worktree_has_unfinished_work(session)
    found_commit = find_resumable_worktree(
        wt_dir, "hourly-fix-tests-fix-tests-agent-1", temp_git_repo
    )
    assert found_commit is not None
    delete_worktree(session)
    assert not session.path.exists()
    assert read_resume_issue(session) is None


def test_resume_meta_updated_at_legacy_and_touch(temp_git_repo: Path) -> None:
    wt_dir = temp_git_repo / ".orc" / "worktrees"
    session = create_worktree(temp_git_repo, wt_dir, "meta-agent-1")
    try:
        t0 = datetime(2027, 1, 1, 0, 0, tzinfo=UTC)
        write_resume_issue(session, "42", updated_at=t0)
        assert read_resume_issue(session) == "42"
        assert read_resume_updated_at(session) == t0
        assert worktree_last_activity(session) == t0

        t1 = t0 + timedelta(hours=2)
        touch_resume_meta(session, updated_at=t1)
        assert read_resume_issue(session) == "42"
        assert read_resume_updated_at(session) == t1

        # Legacy sidecar without updated_at still reads issue and falls back to dir timestamp.
        resume_meta_path(session).write_text(json.dumps({"issue": "77"}) + "\n", encoding="utf-8")
        assert read_resume_issue(session) == "77"
        assert read_resume_updated_at(session) is None
        stamp = session.path.name.rsplit("-", 1)[1]
        expected_stamp = datetime.strptime(stamp, "%Y%m%dT%H%M%S%fZ").replace(tzinfo=UTC)
        assert worktree_last_activity(session) == expected_stamp

        # Non-timestamp dir name falls back to mtime.
        plain_dir = wt_dir / "plain-dir"
        plain_dir.mkdir(parents=True, exist_ok=True)
        mtime = datetime(2026, 6, 1, 12, 0, tzinfo=UTC).timestamp()
        os.utime(plain_dir, (mtime, mtime))
        plain_session = type(session)(path=plain_dir, branch="", repo_root=temp_git_repo)
        assert worktree_last_activity(plain_session) == datetime(2026, 6, 1, 12, 0, tzinfo=UTC)

        assert worktree_current_branch(session.path) == session.branch
        assert worktree_current_branch(plain_dir) == ""
    finally:
        delete_worktree(session)


def test_find_resumable_worktree_max_age_expiry(temp_git_repo: Path) -> None:
    wt_dir = temp_git_repo / ".orc" / "worktrees"
    older = create_worktree(temp_git_repo, wt_dir, "ttl-agent-1")
    newer = create_worktree(temp_git_repo, wt_dir, "ttl-agent-1")
    (older.path / "WIP.txt").write_text("older\n", encoding="utf-8")
    (newer.path / "WIP.txt").write_text("newer\n", encoding="utf-8")

    now = datetime(2027, 1, 2, 12, 0, tzinfo=UTC)
    write_resume_issue(older, "10", updated_at=now - timedelta(minutes=10))
    write_resume_issue(newer, "11", updated_at=now - timedelta(hours=3))

    # max_age_seconds=0 disables expiry, so newest is still returned.
    kept = find_resumable_worktree(wt_dir, "ttl-agent-1", temp_git_repo, max_age_seconds=0, now=now)
    assert kept is not None and kept.path == newer.path

    # With 1h TTL, expired newer is deleted and fresh older is returned.
    found = find_resumable_worktree(
        wt_dir, "ttl-agent-1", temp_git_repo, max_age_seconds=3600, now=now
    )
    assert found is not None and found.path == older.path
    assert not newer.path.exists()
    assert not resume_meta_path(newer).exists()
    branches = subprocess.run(
        ["git", "branch", "--list", newer.branch],
        cwd=str(temp_git_repo),
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert branches.strip() == ""

    # With 5m TTL, older also expires and returns None.
    assert (
        find_resumable_worktree(wt_dir, "ttl-agent-1", temp_git_repo, max_age_seconds=300, now=now)
        is None
    )
    assert not older.path.exists()
    assert not resume_meta_path(older).exists()
