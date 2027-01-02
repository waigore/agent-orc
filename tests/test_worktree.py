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
    path_is_ignored,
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


def test_path_is_ignored_glob_semantics() -> None:
    assert path_is_ignored("scene.uid", ["*.uid"])
    assert path_is_ignored("scenes/sub/player.uid", ["*.uid"])
    assert not path_is_ignored("scenes/sub/player.gd", ["*.uid"])

    assert path_is_ignored("scene.uid", ["**/*.uid"])
    assert path_is_ignored("a/b/scene.uid", ["**/*.uid"])
    assert not path_is_ignored("a/b/scene.tscn", ["**/*.uid"])

    assert path_is_ignored(".godot/cache", [".godot/**"])
    assert path_is_ignored(".godot/imported/foo.ctex", [".godot/**"])
    assert not path_is_ignored("nested/.godot/cache", [".godot/**"])

    assert path_is_ignored(".godot/cache", [".godot/"])
    assert path_is_ignored(".godot/a/b", [".godot/"])
    assert not path_is_ignored("other/.godot/cache", [".godot/"])

    assert path_is_ignored("scenes/hero.uid", ["scenes/*.uid"])
    assert not path_is_ignored("scenes/sub/hero.uid", ["scenes/*.uid"])
    assert not path_is_ignored("hero.uid", ["scenes/*.uid"])


def test_worktree_unfinished_and_find_resumable_with_ignore_patterns(temp_git_repo: Path) -> None:
    wt_dir = temp_git_repo / ".orc" / "worktrees"
    tracked_uid = temp_git_repo / "player.uid"
    tracked_uid.write_text("uid://v1\n", encoding="utf-8")
    subprocess.run(["git", "add", "player.uid"], cwd=str(temp_git_repo), check=True)
    subprocess.run(
        ["git", "commit", "-m", "track uid"],
        cwd=str(temp_git_repo),
        check=True,
        capture_output=True,
    )

    ignored_only = create_worktree(temp_git_repo, wt_dir, "ign-agent-1")
    real_wip = create_worktree(temp_git_repo, wt_dir, "ign-agent-1")
    try:
        # Untracked ignored file at root and inside a brand-new untracked subdir.
        (ignored_only.path / "stray.uid").write_text("uid://stray\n", encoding="utf-8")
        sub = ignored_only.path / "newdir"
        sub.mkdir()
        (sub / "nested.uid").write_text("uid://nested\n", encoding="utf-8")
        assert worktree_has_unfinished_work(ignored_only) is True
        assert worktree_has_unfinished_work(ignored_only, ignore_patterns=["*.uid"]) is False

        # Modifying a tracked ignored file still stays clean under ignore_patterns.
        (ignored_only.path / "player.uid").write_text("uid://v2\n", encoding="utf-8")
        assert worktree_has_unfinished_work(ignored_only, ignore_patterns=["*.uid"]) is False

        # real_wip is older than ignored_only (Wait — created second, so it is newer; swap roles).
        # Make real_wip have ignored + real edits; make a third newest ignored-only worktree.
        (real_wip.path / "stray.uid").write_text("uid://stray\n", encoding="utf-8")
        (real_wip.path / "code.py").write_text("print(1)\n", encoding="utf-8")
        newest_ignored = create_worktree(temp_git_repo, wt_dir, "ign-agent-1")
        (newest_ignored.path / "only.uid").write_text("uid://only\n", encoding="utf-8")

        found = find_resumable_worktree(
            wt_dir, "ign-agent-1", temp_git_repo, ignore_patterns=["*.uid"]
        )
        assert found is not None and found.path == real_wip.path

        # Unpushed local commit still counts as unfinished even with ignore_patterns.
        (newest_ignored.path / "only.uid").unlink()
        (newest_ignored.path / "README.md").write_text("committed\n", encoding="utf-8")
        subprocess.run(
            ["git", "add", "-A"], cwd=str(newest_ignored.path), check=True, capture_output=True
        )
        subprocess.run(
            ["git", "commit", "-m", "local commit"],
            cwd=str(newest_ignored.path),
            check=True,
            capture_output=True,
        )
        assert worktree_has_unfinished_work(newest_ignored, ignore_patterns=["*.uid"]) is True
        delete_worktree(newest_ignored)
    finally:
        delete_worktree(ignored_only)
        delete_worktree(real_wip)


def test_worktree_fingerprint_respects_ignore_patterns(temp_git_repo: Path) -> None:
    wt_dir = temp_git_repo / ".orc" / "worktrees"
    tracked_uid = temp_git_repo / "asset.uid"
    tracked_uid.write_text("uid://1\n", encoding="utf-8")
    subprocess.run(["git", "add", "asset.uid"], cwd=str(temp_git_repo), check=True)
    subprocess.run(
        ["git", "commit", "-m", "add asset uid"],
        cwd=str(temp_git_repo),
        check=True,
        capture_output=True,
    )

    session = create_worktree(temp_git_repo, wt_dir, "fp-ign-agent")
    try:
        fp0 = worktree_fingerprint(session.path, ignore_patterns=["*.uid"])
        assert fp0 is not None

        # Adding/modifying ignored untracked and tracked files does not change fingerprint.
        (session.path / "temp.uid").write_text("uid://a\n", encoding="utf-8")
        (session.path / "asset.uid").write_text("uid://2\n", encoding="utf-8")
        assert worktree_fingerprint(session.path, ignore_patterns=["*.uid"]) == fp0
        # Without ignore_patterns, fingerprint DOES change.
        assert worktree_fingerprint(session.path) != fp0

        # Changing a non-ignored untracked file changes fingerprint.
        (session.path / "note.txt").write_text("real\n", encoding="utf-8")
        fp1 = worktree_fingerprint(session.path, ignore_patterns=["*.uid"])
        assert fp1 is not None and fp1 != fp0

        # Changing a non-ignored tracked file changes fingerprint.
        readme = session.path / "README.md"
        readme.write_text(readme.read_text(encoding="utf-8") + "edit\n", encoding="utf-8")
        fp2 = worktree_fingerprint(session.path, ignore_patterns=["*.uid"])
        assert fp2 is not None and fp2 != fp1
    finally:
        delete_worktree(session)
