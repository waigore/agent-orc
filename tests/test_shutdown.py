from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from agent_orc.config import load_config
from agent_orc.shutdown import ShutdownController, purge_worktrees_dir
from agent_orc.supervisor import run_supervisor
from agent_orc.worktree import (
    create_worktree,
    read_resume_updated_at,
    resume_meta_path,
    write_resume_issue,
)
from helpers import write_test_config


@pytest.mark.asyncio
async def test_force_shutdown_kills_and_purges(
    temp_git_repo: Path, fake_cli: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ORC_FAKE_DELAY", "5")
    monkeypatch.setenv("ORC_FAKE_RECORD", str(tmp_path / "r.jsonl"))
    cfg_dir = temp_git_repo / ".orc"
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=["project-planner-agent"],
        cooldown=0,
        stagger=0,
    )
    config = load_config(cfg_dir)
    shutdown = ShutdownController()

    async def force() -> None:
        await asyncio.sleep(0.3)
        shutdown.force_shutdown()

    task = asyncio.create_task(
        run_supervisor(
            config,
            [config.agents["project-planner-agent"]],
            count=1,
            shutdown=shutdown,
            repo_root=temp_git_repo,
        )
    )
    await force()
    # skill loop should exit soon after shutting_down
    try:
        await asyncio.wait_for(task, timeout=3)
    except TimeoutError:
        task.cancel()
        pytest.fail("supervisor did not stop after force_shutdown")
    wt = temp_git_repo / ".orc" / "worktrees"
    assert not wt.exists() or not any(wt.iterdir())


@pytest.mark.asyncio
async def test_force_shutdown_preserves_unfinished_worktree(
    temp_git_repo: Path, fake_cli: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time

    cfg_dir = temp_git_repo / ".orc"
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=["project-planner-agent"],
        cooldown=0,
        stagger=0,
        preserve_unfinished_work=True,
    )
    config = load_config(cfg_dir)
    shutdown = ShutdownController()
    seen: list[Path] = []

    def leave_wip(_running, _cfg, *, workdir: Path, **_kwargs) -> int:
        seen.append(workdir)
        (workdir / "WIP.txt").write_text("keep me\n", encoding="utf-8")
        while not shutdown.shutting_down:
            time.sleep(0.05)
        return 1

    from agent_orc import supervisor as sup

    monkeypatch.setattr(sup, "run_skill_once", leave_wip)

    async def force() -> None:
        await asyncio.sleep(0.3)
        shutdown.force_shutdown()

    task = asyncio.create_task(
        run_supervisor(
            config,
            [config.agents["project-planner-agent"]],
            count=1,
            shutdown=shutdown,
            repo_root=temp_git_repo,
        )
    )
    await force()
    try:
        await asyncio.wait_for(task, timeout=3)
    except TimeoutError:
        task.cancel()
        pytest.fail("supervisor did not stop after force_shutdown")
    assert seen
    kept = seen[0]
    assert kept.exists()
    assert (kept / "WIP.txt").read_text(encoding="utf-8") == "keep me\n"


def test_confirm_false_resets(monkeypatch: pytest.MonkeyPatch) -> None:
    ctl = ShutdownController(confirm_fn=lambda _m: False)
    ctl.active_pids.add(os_get_fake_pid())
    # simulate first SIGINT with confirm false — should not set shutting_down
    import sys

    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    try:
        ctl._handle_sigint(2, None)
    except SystemExit:
        pytest.fail("should not exit when confirm is False")
    assert ctl.shutting_down is False
    assert ctl._force_count == 0


def test_sighup_forces_shutdown_without_confirm(monkeypatch: pytest.MonkeyPatch) -> None:
    killed: list[int] = []
    ctl = ShutdownController(confirm_fn=lambda _m: False)
    ctl.active_pids.add(4242)
    monkeypatch.setattr("agent_orc.shutdown.os.killpg", lambda pid, _sig: killed.append(pid))
    monkeypatch.setattr("agent_orc.shutdown.os.kill", lambda pid, _sig: killed.append(pid))
    with pytest.raises(SystemExit) as exc:
        ctl._handle_sighup(1, None)
    assert exc.value.code == 129
    assert ctl.shutting_down is True
    assert 4242 in killed
    assert ctl.active_pids == set()


def test_agy_soft_interrupt_then_sigkill(monkeypatch: pytest.MonkeyPatch) -> None:
    import signal as signal_mod

    signals: list[tuple[int, int]] = []
    alive = {9001}

    def fake_killpg(pid: int, sig: int) -> None:
        signals.append((pid, int(sig)))
        if sig in (int(signal_mod.SIGINT), int(signal_mod.SIGTERM)):
            return
        if sig == int(signal_mod.SIGKILL):
            alive.discard(pid)

    def fake_kill(pid: int, sig: int) -> None:
        if sig == 0:
            if pid not in alive:
                raise ProcessLookupError()
            return
        fake_killpg(pid, sig)

    monkeypatch.setattr("agent_orc.shutdown.os.killpg", fake_killpg)
    monkeypatch.setattr("agent_orc.shutdown.os.kill", fake_kill)
    monkeypatch.setattr("agent_orc.shutdown.time.sleep", lambda _s: None)

    ctl = ShutdownController(soft_kill_grace_seconds=0.01)
    ctl.register_pid(9001, soft_interrupt=True)
    ctl.register_pid(9002, soft_interrupt=False)
    ctl.force_shutdown()

    soft = [(p, s) for p, s in signals if p == 9001]
    assert soft[0] == (9001, int(signal_mod.SIGINT))
    assert soft[1] == (9001, int(signal_mod.SIGTERM))
    assert soft[-1] == (9001, int(signal_mod.SIGKILL))
    hard = [(p, s) for p, s in signals if p == 9002]
    assert hard == [(9002, int(signal_mod.SIGKILL))]
    assert ctl.active_pids == set()
    assert ctl.active_children == {}


def test_agy_soft_interrupt_skips_sigkill_when_exited(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import signal as signal_mod

    signals: list[tuple[int, int]] = []

    def fake_killpg(pid: int, sig: int) -> None:
        signals.append((pid, int(sig)))

    def fake_kill(pid: int, sig: int) -> None:
        if sig == 0:
            raise ProcessLookupError()
        fake_killpg(pid, sig)

    monkeypatch.setattr("agent_orc.shutdown.os.killpg", fake_killpg)
    monkeypatch.setattr("agent_orc.shutdown.os.kill", fake_kill)
    monkeypatch.setattr("agent_orc.shutdown.time.sleep", lambda _s: None)

    ctl = ShutdownController(soft_kill_grace_seconds=0.01)
    ctl.register_pid(9001, soft_interrupt=True)
    ctl.force_shutdown()

    # Died on SIGINT: no SIGTERM follow-up, no SIGKILL.
    assert signals == [(9001, int(signal_mod.SIGINT))]
    assert ctl.active_pids == set()
    assert ctl.active_children == {}


def test_install_registers_sighup(monkeypatch: pytest.MonkeyPatch) -> None:
    registered: dict[int, object] = {}
    monkeypatch.setattr(
        "agent_orc.shutdown.signal.signal",
        lambda sig, handler: registered.__setitem__(int(sig), handler),
    )
    ctl = ShutdownController()
    ctl.install()
    import signal as signal_mod

    assert registered[int(signal_mod.SIGINT)] == ctl._handle_sigint
    assert registered[int(signal_mod.SIGTERM)] == ctl._handle_sigint
    assert registered[int(signal_mod.SIGHUP)] == ctl._handle_sighup


def os_get_fake_pid() -> int:
    return 1


def test_purge_worktrees_dir_removes_worktrees_branches_and_orphans(temp_git_repo: Path) -> None:
    import subprocess

    wt_dir = temp_git_repo / ".orc" / "worktrees"
    session = create_worktree(temp_git_repo, wt_dir, "stale-agent-1")
    (session.path / "WIP.txt").write_text("stale\n", encoding="utf-8")
    write_resume_issue(session, "9")
    orphan_meta = wt_dir / "ghost-agent-1-20260101T000000000000Z.orc-resume.json"
    orphan_meta.write_text('{"issue": "8"}\n', encoding="utf-8")

    removed = purge_worktrees_dir(wt_dir, temp_git_repo)
    assert removed == 1
    assert not session.path.exists()
    assert not resume_meta_path(session).exists()
    assert not orphan_meta.exists()

    branches = subprocess.run(
        ["git", "branch", "--list", session.branch],
        cwd=str(temp_git_repo),
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert branches.strip() == ""
    assert purge_worktrees_dir(tmp_missing := temp_git_repo / "does-not-exist", temp_git_repo) == 0
    assert not tmp_missing.exists()


def test_force_shutdown_touches_preserved_worktree_updated_at(temp_git_repo: Path) -> None:
    from datetime import UTC, datetime, timedelta

    wt_dir = temp_git_repo / ".orc" / "worktrees"
    session = create_worktree(temp_git_repo, wt_dir, "touch-agent-1")
    session.preserve_unfinished = True
    (session.path / "WIP.txt").write_text("wip\n", encoding="utf-8")
    old_ts = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    write_resume_issue(session, "15", updated_at=old_ts)

    ctl = ShutdownController()
    ctl.register_worktree(session)
    ctl.force_shutdown()

    assert session.path.exists()
    refreshed = read_resume_updated_at(session)
    assert refreshed is not None
    assert refreshed > old_ts + timedelta(days=1)


def test_force_shutdown_respects_ignore_patterns(temp_git_repo: Path) -> None:
    wt_dir = temp_git_repo / ".orc" / "worktrees"
    ignored_only = create_worktree(temp_git_repo, wt_dir, "ign-shut-1")
    ignored_only.preserve_unfinished = True
    ignored_only.ignore_patterns = ("*.uid",)
    (ignored_only.path / "scene.uid").write_text("uid://temp\n", encoding="utf-8")

    mixed = create_worktree(temp_git_repo, wt_dir, "ign-shut-2")
    mixed.preserve_unfinished = True
    mixed.ignore_patterns = ("*.uid",)
    (mixed.path / "scene.uid").write_text("uid://temp\n", encoding="utf-8")
    (mixed.path / "real.txt").write_text("keep\n", encoding="utf-8")

    ctl = ShutdownController()
    ctl.register_worktree(ignored_only)
    ctl.register_worktree(mixed)
    ctl.force_shutdown()

    assert not ignored_only.path.exists()
    assert mixed.path.exists()
