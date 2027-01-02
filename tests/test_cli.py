from __future__ import annotations

from pathlib import Path

import pytest

from agent_orc.cli import build_parser, run
from helpers import write_test_config


def test_dump_config_prints_yaml_and_skips_run(
    temp_git_repo: Path, fake_cli: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import yaml

    cfg_dir = temp_git_repo / ".orc"
    write_test_config(cfg_dir, fake_cli=fake_cli)
    args = build_parser().parse_args(
        [
            "--dump-config",
            "--config-dir",
            str(cfg_dir),
            "--repo-root",
            str(temp_git_repo),
        ]
    )
    code = run(args)
    assert code == 0
    out = capsys.readouterr().out
    data = yaml.safe_load(out)
    assert data["orchestrator"]["cooldown_seconds"] == 0
    assert "fake" in data["providers"]
    assert "project-planner-agent" in data["agents"]
    # No supervisor side effects: nothing ran, no logs were created.
    assert not (temp_git_repo / ".orc" / "logs").exists()
    assert not list((temp_git_repo / ".orc" / "worktrees").glob("*"))


def test_cli_smoke_all_eight(
    temp_git_repo: Path, fake_cli: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ORC_FAKE_RECORD", str(tmp_path / "r.jsonl"))
    monkeypatch.chdir(temp_git_repo)
    names = [
        "project-planner-agent",
        "issue-workflow-review-agent",
        "issue-workflow-refine-agent",
        "issue-workflow-clarify-agent",
        "issue-workflow-implement-agent",
        "issue-workflow-verify-agent",
        "issue-workflow-accept-agent",
        "babysit-pr-agent",
    ]
    cfg_dir = temp_git_repo / ".orc"
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=names,
        cooldown=0,
        stagger=0,
    )
    args = build_parser().parse_args(
        ["-n", "1", "--yes", "--config-dir", str(cfg_dir), "--repo-root", str(temp_git_repo)]
    )
    code = run(args)
    assert code == 0
    for name in names:
        logs = list((temp_git_repo / ".orc" / "logs" / name).glob("run-*.log"))
        assert len(logs) == 1, name
    wt = temp_git_repo / ".orc" / "worktrees"
    assert not wt.exists() or not any(wt.iterdir())


def test_purge_worktrees_flag_and_dump_config_does_not_purge(
    temp_git_repo: Path, fake_cli: Path
) -> None:
    import subprocess

    from agent_orc.worktree import create_worktree, resume_meta_path, write_resume_issue

    cfg_dir = temp_git_repo / ".orc"
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=["project-planner-agent"],
        cooldown=0,
        stagger=0,
        preserve_unfinished_work=True,
    )
    wt_dir = temp_git_repo / ".orc" / "worktrees"
    leftover = create_worktree(temp_git_repo, wt_dir, "project-planner-agent-1")
    (leftover.path / "STALE.txt").write_text("stale\n", encoding="utf-8")
    write_resume_issue(leftover, "12")
    orphan = wt_dir / "orphan-20260101T000000000000Z.orc-resume.json"
    orphan.write_text('{"issue": "3"}\n', encoding="utf-8")

    dump_args = build_parser().parse_args(
        [
            "--dump-config",
            "--purge-worktrees",
            "--config-dir",
            str(cfg_dir),
            "--repo-root",
            str(temp_git_repo),
        ]
    )
    assert run(dump_args) == 0
    assert leftover.path.exists()
    assert orphan.exists()

    run_args = build_parser().parse_args(
        [
            "-n",
            "1",
            "--yes",
            "--purge-worktrees",
            "--config-dir",
            str(cfg_dir),
            "--repo-root",
            str(temp_git_repo),
        ]
    )
    assert run(run_args) == 0
    assert not leftover.path.exists()
    assert not resume_meta_path(leftover).exists()
    assert not orphan.exists()
    branches = subprocess.run(
        ["git", "branch", "--list", leftover.branch],
        cwd=str(temp_git_repo),
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert branches.strip() == ""


def test_no_resume_flag_leaves_leftover_and_uses_fresh_worktree(
    temp_git_repo: Path, fake_cli: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_orc import supervisor as sup
    from agent_orc.worktree import create_worktree, write_resume_issue

    cfg_dir = temp_git_repo / ".orc"
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=["project-planner-agent"],
        cooldown=0,
        stagger=0,
        preserve_unfinished_work=True,
    )
    wt_dir = temp_git_repo / ".orc" / "worktrees"
    leftover = create_worktree(temp_git_repo, wt_dir, "project-planner-agent-1")
    (leftover.path / "KEEP.txt").write_text("keep\n", encoding="utf-8")
    write_resume_issue(leftover, "none")

    seen: list[Path] = []

    def fresh_run(running, _cfg, *, workdir: Path, **_kwargs) -> int:
        seen.append(workdir)
        assert not running.prompt.startswith("Continuation:")
        return 0

    monkeypatch.setattr(sup, "run_skill_once", fresh_run)
    args = build_parser().parse_args(
        [
            "-n",
            "1",
            "--yes",
            "--no-resume",
            "--config-dir",
            str(cfg_dir),
            "--repo-root",
            str(temp_git_repo),
        ]
    )
    assert run(args) == 0
    assert leftover.path.exists()
    assert seen and seen[0] != leftover.path
