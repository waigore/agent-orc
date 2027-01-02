from __future__ import annotations

import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

from agent_orc.worktree import (
    create_worktree,
    inspect_worktrees,
    write_resume_issue,
)


def _commit(workdir: Path, name: str) -> None:
    (workdir / name).write_text("commit content\n", encoding="utf-8")
    subprocess.run(["git", "add", name], cwd=workdir, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", f"add {name}"],
        cwd=workdir,
        check=True,
        capture_output=True,
    )


def test_inspect_worktrees_reports_status_issue_and_active(temp_git_repo: Path) -> None:
    wt_dir = temp_git_repo / ".orc" / "worktrees"
    session = create_worktree(temp_git_repo, wt_dir, "agent-1")
    write_resume_issue(session, "42")
    _commit(session.path, "new-file.txt")
    (session.path / "README.md").write_text("changed\n", encoding="utf-8")
    (session.path / "scratch.txt").write_text("untracked\n", encoding="utf-8")

    now = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(days=2600)
    infos = inspect_worktrees(wt_dir, temp_git_repo, active_paths=[session.path], now=now)
    assert len(infos) == 1
    info = infos[0]
    assert info.name == session.path.name
    assert info.path == session.path
    assert info.branch == session.branch
    assert info.active is True
    assert info.issue == "42"
    assert info.dirty_files == 1
    assert info.untracked_files == 1
    assert info.commits_ahead == 1
    assert info.has_unfinished_work is True
    assert info.last_activity_at.endswith("Z")
    assert info.age_seconds >= 0
    data = info.to_dict()
    assert data["path"] == str(session.path)
    assert data["active"] is True


def test_inspect_worktrees_empty_and_ignore_patterns(temp_git_repo: Path) -> None:
    wt_dir = temp_git_repo / ".orc" / "worktrees"
    assert inspect_worktrees(temp_git_repo / "missing", temp_git_repo) == []

    session = create_worktree(temp_git_repo, wt_dir, "ignored-1")
    (session.path / "scene.uid").write_text("uid://tmp\n", encoding="utf-8")
    infos = inspect_worktrees(
        wt_dir,
        temp_git_repo,
        ignore_patterns=("*.uid",),
        now=datetime(2026, 1, 1, tzinfo=UTC),
    )
    assert len(infos) == 1
    assert infos[0].dirty_files == 0
    assert infos[0].untracked_files == 0
    assert infos[0].has_unfinished_work is False
    assert infos[0].active is False


def test_inspect_worktrees_skips_non_directories_and_junk(temp_git_repo: Path) -> None:
    wt_dir = temp_git_repo / ".orc" / "worktrees"
    wt_dir.mkdir(parents=True, exist_ok=True)
    (wt_dir / "stray-file.txt").write_text("x\n", encoding="utf-8")
    junk = wt_dir / "junk-dir"
    junk.mkdir()
    infos = inspect_worktrees(wt_dir, temp_git_repo)
    assert len(infos) == 1
    assert infos[0].name == "junk-dir"
    assert infos[0].branch == ""
