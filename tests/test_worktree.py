from __future__ import annotations

import subprocess
from pathlib import Path

from agent_orc.worktree import create_worktree, delete_worktree, worktree_fingerprint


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
