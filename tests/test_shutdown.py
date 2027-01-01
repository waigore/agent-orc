from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from agent_orc.config import load_config
from agent_orc.shutdown import ShutdownController
from agent_orc.supervisor import run_supervisor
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
