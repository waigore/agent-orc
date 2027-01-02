from __future__ import annotations

import os
from pathlib import Path

import pytest

from agent_orc import messaging
from agent_orc import supervisor as sup
from agent_orc.api import ApiContext
from agent_orc.config import load_config
from agent_orc.state import (
    DaemonState,
    load_runs_ledger,
    read_discovery,
    write_discovery_file,
)
from agent_orc.supervisor import run_supervisor
from helpers import write_test_config


def _ctx(config, temp_git_repo: Path) -> ApiContext:
    state = DaemonState()
    return ApiContext(
        state=state,
        config=config,
        token="run-token",
        repo_root=temp_git_repo,
        logs_dir=temp_git_repo / ".orc" / "logs",
        worktrees_dir=temp_git_repo / ".orc" / "worktrees",
        port=43210,
    )


@pytest.mark.asyncio
async def test_run_supervisor_writes_ledger_emits_events_and_cleans_discovery(
    temp_git_repo: Path, fake_cli: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    messaging.clear_subscribers()
    seen: dict[str, list[object]] = {}
    for topic in (
        "slot.state",
        "run.start",
        "run.end",
        "housekeeping.done",
        "skill.start",
        "skill.end",
    ):
        messaging.subscribe(topic, lambda payload, t=topic: seen.setdefault(t, []).append(payload))
    cfg_dir = temp_git_repo / ".orc"
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=["project-planner-agent"],
        cooldown=0,
        stagger=0,
    )
    config = load_config(cfg_dir)
    code = await run_supervisor(
        config,
        [config.agents["project-planner-agent"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert not (cfg_dir / "daemon.json").exists()
    rows = load_runs_ledger(temp_git_repo / ".orc" / "logs")
    assert len(rows) == 1
    row = rows[0]
    assert row["agent"] == "project-planner-agent"
    assert row["status"] == "succeeded"
    assert row["exit_code"] == 0
    assert row["iterations"] == 1
    assert row["run_id"].startswith("project-planner-agent-1-")
    assert row["log_path"].endswith(".log")
    assert Path(row["log_path"]).is_file()
    assert row["finished_at"] is not None
    assert row["duration_seconds"] is not None
    assert seen["run.start"] and seen["run.end"]
    assert seen["housekeeping.done"]
    assert seen["slot.state"]
    final_slots = [p for p in seen["slot.state"] if isinstance(p, dict) and p["state"] == "stopped"]
    assert final_slots
    messaging.clear_subscribers()


@pytest.mark.asyncio
async def test_control_disabled_skips_server_and_discovery(
    temp_git_repo: Path, fake_cli: Path
) -> None:
    cfg_dir = temp_git_repo / ".orc"
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=["project-planner-agent"],
        cooldown=0,
        stagger=0,
    )
    config = load_config(cfg_dir)
    config.orchestrator.control_enabled = False
    code = await run_supervisor(
        config,
        [config.agents["project-planner-agent"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert not (cfg_dir / "daemon.json").exists()


@pytest.mark.asyncio
async def test_finite_run_does_not_clobber_live_daemon_discovery(
    temp_git_repo: Path, fake_cli: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_dir = temp_git_repo / ".orc"
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=["project-planner-agent"],
        cooldown=0,
        stagger=0,
    )
    config = load_config(cfg_dir)
    existing = write_discovery_file(
        cfg_dir,
        host="127.0.0.1",
        port=5555,
        token="other-daemon-token",
        repo_root=temp_git_repo,
        logs_dir=temp_git_repo / ".orc" / "logs",
        version="0.1.0",
        pid=424242,
    )
    monkeypatch.setattr(sup, "pid_is_alive", lambda pid: True)
    monkeypatch.setattr(sup, "check_health", lambda *a, **k: True)
    code = await run_supervisor(
        config,
        [config.agents["project-planner-agent"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert existing.exists()
    data = read_discovery(existing)
    assert data is not None
    assert data["pid"] == 424242
    assert data["token"] == "other-daemon-token"


@pytest.mark.asyncio
async def test_maybe_write_discovery_handles_new_healthy_unhealthy_and_daemon(
    temp_git_repo: Path, fake_cli: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_dir = temp_git_repo / ".orc"
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=["project-planner-agent"],
        cooldown=0,
        stagger=0,
    )
    config = load_config(cfg_dir)
    ctx = _ctx(config, temp_git_repo)

    # No existing file: writes always.
    path = await sup._maybe_write_discovery(config, ctx, count=1)
    assert path is not None and path.exists()
    data = read_discovery(path)
    assert data is not None
    assert data["pid"] == os.getpid()
    assert data["token"] == "run-token"
    assert data["port"] == 43210

    # Existing live daemon, healthy, finite run: keep existing file.
    write_discovery_file(
        cfg_dir,
        host="127.0.0.1",
        port=1234,
        token="live-token",
        repo_root=temp_git_repo,
        logs_dir=temp_git_repo / ".orc" / "logs",
        version="0.1.0",
        pid=999999,
    )
    monkeypatch.setattr(sup, "pid_is_alive", lambda pid: True)
    monkeypatch.setattr(sup, "check_health", lambda *a, **k: True)
    assert await sup._maybe_write_discovery(config, ctx, count=1) is None
    kept = read_discovery(path)
    assert kept is not None and kept["token"] == "live-token"

    # Existing live daemon, unhealthy: finite run takes over the file.
    monkeypatch.setattr(sup, "check_health", lambda *a, **k: False)
    written = await sup._maybe_write_discovery(config, ctx, count=1)
    assert written is not None
    data = read_discovery(written)
    assert data is not None and data["token"] == "run-token"

    # Daemon mode (count=None) always writes without probing.
    write_discovery_file(
        cfg_dir,
        host="127.0.0.1",
        port=1234,
        token="live-token",
        repo_root=temp_git_repo,
        logs_dir=temp_git_repo / ".orc" / "logs",
        version="0.1.0",
        pid=999999,
    )
    written = await sup._maybe_write_discovery(config, ctx, count=None)
    assert written is not None
    data = read_discovery(written)
    assert data is not None and data["token"] == "run-token"
