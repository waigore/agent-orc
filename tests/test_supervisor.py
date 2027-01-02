from __future__ import annotations

import asyncio
import json
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from agent_orc.config import load_config
from agent_orc.shutdown import ShutdownController
from agent_orc.supervisor import run_supervisor
from helpers import write_test_config


def _write_chain_config(
    cfg_dir: Path,
    *,
    fake_cli: Path,
    cooldown: float = 0,
    stagger: float = 0,
    gate_initial: float = 0,
    gate_max: float = 60,
    composite_gate: list[str] | None = None,
    step_gates: dict[str, list[str]] | None = None,
    step_cooldowns: dict[str, float] | None = None,
    composite_cooldown: float | None = None,
) -> None:
    """Write leaf agents + a two-step composite for chain supervisor tests."""
    cfg_dir.mkdir(parents=True, exist_ok=True)
    step_gates = step_gates or {}
    step_cooldowns = step_cooldowns or {}
    leaves = ["step-alpha", "step-beta"]
    agent_map: dict = {}
    for name in leaves:
        entry: dict = {
            "skill": name,
            "provider": "fake",
            "enabled": True,
            "prompt": f"run {name}",
        }
        if name in step_gates:
            entry["gate"] = {"command": step_gates[name]}
        if name in step_cooldowns:
            entry["cooldown_seconds"] = step_cooldowns[name]
        agent_map[name] = entry
    composite: dict = {
        "enabled": True,
        "chain": list(leaves),
    }
    if composite_gate is not None:
        composite["gate"] = {"command": composite_gate}
    if composite_cooldown is not None:
        composite["cooldown_seconds"] = composite_cooldown
    agent_map["chain-ab"] = composite
    agent_map["solo-agent"] = {
        "skill": "solo-agent",
        "provider": "fake",
        "enabled": True,
        "prompt": "run solo",
    }
    data = {
        "orchestrator": {
            "cooldown_seconds": cooldown,
            "gate_backoff_initial_seconds": gate_initial,
            "gate_backoff_max_seconds": gate_max,
            "stagger_seconds": stagger,
            "worktrees_dir": ".orc/worktrees",
            "logs_dir": ".orc/logs",
            "repo_root": ".",
            "pull_before_run": False,
            "default_branch": "main",
            "preserve_unfinished_work": False,
        },
        "providers": {
            "fake": {
                "command": [
                    "python3",
                    str(fake_cli),
                    "{skill}",
                ]
            }
        },
        "agents": agent_map,
    }
    (cfg_dir / "config.yaml").write_text(yaml.dump(data), encoding="utf-8")


@pytest.mark.asyncio
async def test_limited_count_one_skill(
    temp_git_repo: Path, fake_cli: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = tmp_path / "record.jsonl"
    monkeypatch.setenv("ORC_FAKE_RECORD", str(record))
    cfg_dir = temp_git_repo / ".orc"
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=["issue-workflow-review-agent"],
        cooldown=0,
        stagger=0,
    )
    config = load_config(cfg_dir)
    agents = [config.agents["issue-workflow-review-agent"]]
    code = await run_supervisor(config, agents, count=2, repo_root=temp_git_repo)
    assert code == 0
    lines = record.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2
    wt = temp_git_repo / ".orc" / "worktrees"
    assert not any(wt.iterdir()) if wt.exists() else True
    logs = list((temp_git_repo / ".orc" / "logs" / "issue-workflow-review-agent").glob("run-*.log"))
    assert len(logs) == 2


@pytest.mark.asyncio
async def test_two_skills_parallel(
    temp_git_repo: Path, fake_cli: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ORC_FAKE_DELAY", "0.15")
    record = tmp_path / "record.jsonl"
    monkeypatch.setenv("ORC_FAKE_RECORD", str(record))
    cfg_dir = temp_git_repo / ".orc"
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=["project-planner-agent", "issue-workflow-review-agent"],
        cooldown=0,
        stagger=0,
    )
    config = load_config(cfg_dir)
    agents = list(config.agents.values())
    t0 = time.monotonic()
    code = await run_supervisor(config, agents, count=1, repo_root=temp_git_repo)
    elapsed = time.monotonic() - t0
    assert code == 0
    assert len(record.read_text(encoding="utf-8").strip().splitlines()) == 2
    # parallel: well under sequential 2 * delay (+ overhead)
    assert elapsed < 0.7


@pytest.mark.asyncio
async def test_stagger(
    temp_git_repo: Path, fake_cli: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    starts: list[float] = []
    monkeypatch.setenv("ORC_FAKE_RECORD", str(tmp_path / "r.jsonl"))

    # wrap run_skill_once timing via delay 0 and stagger on supervisor
    cfg_dir = temp_git_repo / ".orc"
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=["a", "b", "c"],
        cooldown=0,
        stagger=0.2,
    )
    # rewrite agent names properly
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=[
            "project-planner-agent",
            "issue-workflow-review-agent",
            "issue-workflow-refine-agent",
        ],
        cooldown=0,
        stagger=0.2,
    )
    config = load_config(cfg_dir)
    agents = list(config.agents.values())

    original = run_supervisor.__module__
    from agent_orc import supervisor as sup

    real_run = sup.run_skill_once

    def timed_run(*args, **kwargs):
        starts.append(time.monotonic())
        return real_run(*args, **kwargs)

    monkeypatch.setattr(sup, "run_skill_once", timed_run)
    await run_supervisor(config, agents, count=1, repo_root=temp_git_repo)
    assert len(starts) == 3
    assert starts[1] - starts[0] >= 0.15
    assert starts[2] - starts[1] >= 0.15
    _ = original


@pytest.mark.asyncio
async def test_cooldown_between_runs(
    temp_git_repo: Path, fake_cli: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    times: list[float] = []
    cfg_dir = temp_git_repo / ".orc"
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=["project-planner-agent"],
        cooldown=0.3,
        stagger=0,
    )
    config = load_config(cfg_dir)
    from agent_orc import supervisor as sup

    real = sup.run_skill_once

    def wrapped(*a, **k):
        times.append(time.monotonic())
        return real(*a, **k)

    monkeypatch.setattr(sup, "run_skill_once", wrapped)
    await run_supervisor(
        config,
        [config.agents["project-planner-agent"]],
        count=2,
        repo_root=temp_git_repo,
    )
    assert len(times) == 2
    assert times[1] - times[0] >= 0.25


@pytest.mark.asyncio
async def test_per_agent_cooldown_is_independent(
    temp_git_repo: Path, fake_cli: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slept: list[float] = []

    async def record(seconds: float, shutdown: ShutdownController) -> None:
        slept.append(seconds)
        _ = shutdown

    from agent_orc import supervisor as sup

    monkeypatch.setattr(sup, "_sleep_interruptible", record)
    cfg_dir = temp_git_repo / ".orc"
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=["project-planner-agent", "issue-workflow-review-agent"],
        cooldown=10,
        stagger=0,
        agent_timing={
            "project-planner-agent": {"cooldown_seconds": 4},
            "issue-workflow-review-agent": {"cooldown_seconds": 7},
        },
    )
    config = load_config(cfg_dir)
    code = await run_supervisor(
        config,
        [
            config.agents["project-planner-agent"],
            config.agents["issue-workflow-review-agent"],
        ],
        count=2,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert sorted(slept) == [4, 7]


@pytest.mark.asyncio
async def test_agent_cooldown_zero_skips_orchestrator_pause(
    temp_git_repo: Path, fake_cli: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slept: list[float] = []

    async def record(seconds: float, shutdown: ShutdownController) -> None:
        slept.append(seconds)
        _ = shutdown

    from agent_orc import supervisor as sup

    monkeypatch.setattr(sup, "_sleep_interruptible", record)
    cfg_dir = temp_git_repo / ".orc"
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=["project-planner-agent"],
        cooldown=10,
        stagger=0,
        agent_timing={"project-planner-agent": {"cooldown_seconds": 0}},
    )
    config = load_config(cfg_dir)
    code = await run_supervisor(
        config,
        [config.agents["project-planner-agent"]],
        count=2,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert slept == []


@pytest.mark.asyncio
async def test_per_agent_gate_backoff(
    temp_git_repo: Path, fake_cli: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slept: list[float] = []

    async def record(seconds: float, shutdown: ShutdownController) -> None:
        slept.append(seconds)
        _ = shutdown

    from agent_orc import supervisor as sup

    monkeypatch.setattr(sup, "_sleep_interruptible", record)
    gate_script = tmp_path / "gate.sh"
    state = tmp_path / "gate_state"
    state.write_text("0", encoding="utf-8")
    gate_script.write_text(
        f"""#!/bin/sh
n=$(cat "{state}")
n=$((n+1))
echo "$n" > "{state}"
if [ "$n" -lt 4 ]; then exit 1; fi
exit 0
""",
        encoding="utf-8",
    )
    gate_script.chmod(0o755)
    cfg_dir = temp_git_repo / ".orc"
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=["issue-workflow-review-agent"],
        cooldown=10,
        gate_initial=11,
        gate_max=60,
        stagger=0,
        gates={"issue-workflow-review-agent": [str(gate_script)]},
        agent_timing={
            "issue-workflow-review-agent": {
                "cooldown_seconds": 9,
                "gate_backoff_initial_seconds": 2,
                "gate_backoff_max_seconds": 5,
            }
        },
    )
    config = load_config(cfg_dir)
    code = await run_supervisor(
        config,
        [config.agents["issue-workflow-review-agent"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert slept == [2, 4, 5]


@pytest.mark.asyncio
async def test_zero_gate_backoff_does_not_grow(
    temp_git_repo: Path, fake_cli: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slept: list[float] = []

    async def record(seconds: float, shutdown: ShutdownController) -> None:
        slept.append(seconds)
        _ = shutdown

    from agent_orc import supervisor as sup

    monkeypatch.setattr(sup, "_sleep_interruptible", record)
    gate_script = tmp_path / "gate.sh"
    state = tmp_path / "gate_state"
    state.write_text("0", encoding="utf-8")
    gate_script.write_text(
        f"""#!/bin/sh
n=$(cat "{state}")
n=$((n+1))
echo "$n" > "{state}"
if [ "$n" -lt 3 ]; then exit 1; fi
exit 0
""",
        encoding="utf-8",
    )
    gate_script.chmod(0o755)
    cfg_dir = temp_git_repo / ".orc"
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=["issue-workflow-review-agent"],
        cooldown=10,
        stagger=0,
        gates={"issue-workflow-review-agent": [str(gate_script)]},
        agent_timing={"issue-workflow-review-agent": {"gate_backoff_initial_seconds": 0}},
    )
    config = load_config(cfg_dir)
    code = await run_supervisor(
        config,
        [config.agents["issue-workflow-review-agent"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert slept == [0, 0]


@pytest.mark.asyncio
async def test_gate_skip_no_cli(
    temp_git_repo: Path, fake_cli: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = tmp_path / "record.jsonl"
    monkeypatch.setenv("ORC_FAKE_RECORD", str(record))
    cfg_dir = temp_git_repo / ".orc"
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=["issue-workflow-review-agent"],
        cooldown=0.05,
        stagger=0,
        gate_max=0.05,
        gates={"issue-workflow-review-agent": ["false"]},
    )
    config = load_config(cfg_dir)
    shutdown = ShutdownController()

    async def stop_soon() -> None:
        await asyncio.sleep(0.25)
        shutdown.shutting_down = True

    stopper = asyncio.create_task(stop_soon())
    code = await run_supervisor(
        config,
        [config.agents["issue-workflow-review-agent"]],
        count=1,
        shutdown=shutdown,
        repo_root=temp_git_repo,
    )
    await stopper
    assert code == 0
    assert not record.exists() or record.read_text().strip() == ""


@pytest.mark.asyncio
async def test_gate_then_pass_counts_once(
    temp_git_repo: Path, fake_cli: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = tmp_path / "record.jsonl"
    monkeypatch.setenv("ORC_FAKE_RECORD", str(record))
    gate_script = tmp_path / "gate.sh"
    state = tmp_path / "gate_state"
    state.write_text("0", encoding="utf-8")
    gate_script.write_text(
        f"""#!/bin/sh
n=$(cat "{state}")
n=$((n+1))
echo "$n" > "{state}"
if [ "$n" -lt 3 ]; then exit 1; fi
exit 0
""",
        encoding="utf-8",
    )
    gate_script.chmod(0o755)
    cfg_dir = temp_git_repo / ".orc"
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=["issue-workflow-review-agent"],
        cooldown=0.05,
        stagger=0,
        gate_max=0.05,
        gates={"issue-workflow-review-agent": [str(gate_script)]},
    )
    config = load_config(cfg_dir)
    code = await run_supervisor(
        config,
        [config.agents["issue-workflow-review-agent"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert len(record.read_text(encoding="utf-8").strip().splitlines()) == 1


@pytest.mark.asyncio
async def test_pull_only_after_gate_pass(
    temp_git_repo: Path, fake_cli: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pulls: list[str] = []
    cfg_dir = temp_git_repo / ".orc"
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=["issue-workflow-review-agent"],
        cooldown=0,
        stagger=0,
        pull_before_run=True,
        gates={"issue-workflow-review-agent": ["true"]},
    )
    config = load_config(cfg_dir)
    from agent_orc import supervisor as sup

    monkeypatch.setattr(sup, "pull_repo", lambda root, branch: pulls.append(branch))
    await run_supervisor(
        config,
        [config.agents["issue-workflow-review-agent"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert pulls == ["main"]


@pytest.mark.asyncio
async def test_agent_failure_continues(
    temp_git_repo: Path, fake_cli: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ORC_FAKE_EXIT", "1")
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
    code = await run_supervisor(
        config,
        [config.agents["project-planner-agent"]],
        count=2,
        repo_root=temp_git_repo,
    )
    assert code == 0
    wt = temp_git_repo / ".orc" / "worktrees"
    assert not wt.exists() or not any(wt.iterdir())


def _issues_command(numbers: list[int]) -> list[str]:
    payload = json.dumps([{"number": number} for number in numbers])
    return ["python3", "-c", f"print({payload!r})"]


def _track_runs(monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    from agent_orc import supervisor as sup

    real = sup.run_skill_once
    state: dict[str, object] = {"active": 0, "max": 0, "prompts": [], "live": set()}
    lock = threading.Lock()

    def wrapped(agent_cfg, *args, **kwargs):
        issue = kwargs.get("issue")
        with lock:
            state["active"] = int(state["active"]) + 1
            state["max"] = max(int(state["max"]), int(state["active"]))
            prompts = state["prompts"]
            assert isinstance(prompts, list)
            prompts.append(agent_cfg.prompt)
            live = state["live"]
            assert isinstance(live, set)
            if issue in live:
                state["overlap"] = True
            live.add(issue)
        try:
            return real(agent_cfg, *args, **kwargs)
        finally:
            with lock:
                state["active"] = int(state["active"]) - 1
                live = state["live"]
                assert isinstance(live, set)
                live.discard(issue)

    monkeypatch.setattr(sup, "run_skill_once", wrapped)
    return state


@pytest.mark.asyncio
async def test_parallel_slots_claim_distinct_issues(
    temp_git_repo: Path, fake_cli: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ORC_FAKE_DELAY", "0.2")
    tracked = _track_runs(monkeypatch)
    cfg_dir = temp_git_repo / ".orc"
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=["issue-workflow-review-agent"],
        cooldown=0,
        stagger=0,
        agent_timing={
            "issue-workflow-review-agent": {
                "parallel_run": 2,
                "prompt": "id={parallel_id} issue={issue}",
                "issues": {"command": _issues_command([12, 4])},
            }
        },
    )
    config = load_config(cfg_dir)
    code = await run_supervisor(
        config,
        [config.agents["issue-workflow-review-agent"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert tracked["max"] == 2
    assert tracked.get("overlap") is not True
    prompts = tracked["prompts"]
    assert isinstance(prompts, list)
    assert {prompt.split()[0] for prompt in prompts} == {"id=1", "id=2"}
    assert {prompt.split()[1] for prompt in prompts} == {"issue=4", "issue=12"}


@pytest.mark.asyncio
async def test_parallel_slots_skip_parent_with_open_sub_issues(
    temp_git_repo: Path, fake_cli: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tracked = _track_runs(monkeypatch)
    payload = json.dumps(
        [
            {
                "number": 12,
                "sub_issues": [{"number": 13, "state": "OPEN"}, {"number": 14, "state": "OPEN"}],
            },
            {"number": 13},
            {"number": 14},
        ]
    )
    cfg_dir = temp_git_repo / ".orc"
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=["issue-workflow-review-agent"],
        cooldown=0,
        stagger=0,
        agent_timing={
            "issue-workflow-review-agent": {
                "parallel_run": 2,
                "prompt": "id={parallel_id} issue={issue}",
                "issues": {"command": ["python3", "-c", f"print({payload!r})"]},
            }
        },
    )
    config = load_config(cfg_dir)
    code = await run_supervisor(
        config,
        [config.agents["issue-workflow-review-agent"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    prompts = tracked["prompts"]
    assert isinstance(prompts, list)
    assert {prompt.split()[1] for prompt in prompts} <= {"issue=13", "issue=14"}


@pytest.mark.asyncio
async def test_parallel_slots_wait_for_a_free_issue(
    temp_git_repo: Path, fake_cli: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ORC_FAKE_DELAY", "0.15")
    monkeypatch.setenv("ORC_FAKE_EXIT", "1")
    tracked = _track_runs(monkeypatch)
    cfg_dir = temp_git_repo / ".orc"
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=["issue-workflow-review-agent", "issue-workflow-refine-agent"],
        cooldown=0,
        stagger=0,
        gate_initial=0.05,
        gate_max=0.05,
        agent_timing={
            name: {
                "parallel_run": 2,
                "prompt": "id={parallel_id} issue={issue}",
                "issues": {"command": _issues_command([7])},
            }
            for name in (
                "issue-workflow-review-agent",
                "issue-workflow-refine-agent",
            )
        },
    )
    config = load_config(cfg_dir)
    code = await asyncio.wait_for(
        run_supervisor(
            config,
            [
                config.agents["issue-workflow-review-agent"],
                config.agents["issue-workflow-refine-agent"],
            ],
            count=1,
            repo_root=temp_git_repo,
        ),
        timeout=5,
    )
    assert code == 0
    assert tracked["max"] == 1
    assert tracked.get("overlap") is not True
    prompts = tracked["prompts"]
    assert isinstance(prompts, list)
    assert len(prompts) == 4
    assert {prompt.split()[1] for prompt in prompts} == {"issue=7"}


@pytest.mark.asyncio
async def test_parallel_without_issues_command_gets_ids_only(
    temp_git_repo: Path, fake_cli: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ORC_FAKE_DELAY", "0.15")
    tracked = _track_runs(monkeypatch)
    cfg_dir = temp_git_repo / ".orc"
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=["project-planner-agent"],
        cooldown=0,
        stagger=0,
        agent_timing={
            "project-planner-agent": {
                "parallel_run": 2,
                "prompt": "id={parallel_id} issue={issue}",
            }
        },
    )
    config = load_config(cfg_dir)
    code = await run_supervisor(
        config,
        [config.agents["project-planner-agent"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert tracked["max"] == 2
    prompts = tracked["prompts"]
    assert isinstance(prompts, list)
    assert sorted(prompts) == ["id=1 issue=none", "id=2 issue=none"]


@pytest.mark.asyncio
async def test_single_slot_does_not_claim(
    temp_git_repo: Path, fake_cli: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = tmp_path / "issues-called"
    script = tmp_path / "issues.py"
    script.write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).write_text('called')\nprint('[]')\n",
        encoding="utf-8",
    )
    tracked = _track_runs(monkeypatch)
    cfg_dir = temp_git_repo / ".orc"
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=["issue-workflow-review-agent"],
        cooldown=0,
        stagger=0,
        agent_timing={
            "issue-workflow-review-agent": {
                "prompt": "id={parallel_id} issue={issue}",
                "issues": {"command": ["python3", str(script)]},
            }
        },
    )
    config = load_config(cfg_dir)
    code = await run_supervisor(
        config,
        [config.agents["issue-workflow-review-agent"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert not marker.exists()
    assert tracked["prompts"] == ["id=1 issue=none"]


@pytest.mark.asyncio
async def test_claim_miss_does_not_start_cli(
    temp_git_repo: Path, fake_cli: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = tmp_path / "record.jsonl"
    monkeypatch.setenv("ORC_FAKE_RECORD", str(record))
    cfg_dir = temp_git_repo / ".orc"
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=["issue-workflow-review-agent"],
        cooldown=0,
        stagger=0,
        gate_initial=0.05,
        gate_max=0.05,
        agent_timing={
            "issue-workflow-review-agent": {
                "parallel_run": 2,
                "issues": {"command": _issues_command([])},
            }
        },
    )
    config = load_config(cfg_dir)
    shutdown = ShutdownController()

    async def stop_soon() -> None:
        await asyncio.sleep(0.2)
        shutdown.shutting_down = True

    stopper = asyncio.create_task(stop_soon())
    code = await run_supervisor(
        config,
        [config.agents["issue-workflow-review-agent"]],
        count=1,
        shutdown=shutdown,
        repo_root=temp_git_repo,
    )
    await stopper
    assert code == 0
    assert not record.exists() or record.read_text().strip() == ""


@pytest.mark.asyncio
async def test_gate_miss_skips_issue_claim(
    temp_git_repo: Path, fake_cli: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = tmp_path / "issues-called"
    script = tmp_path / "issues.py"
    script.write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).write_text('called')\nprint('[]')\n",
        encoding="utf-8",
    )
    cfg_dir = temp_git_repo / ".orc"
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=["issue-workflow-review-agent"],
        cooldown=0,
        stagger=0,
        gate_initial=0.05,
        gate_max=0.05,
        gates={"issue-workflow-review-agent": ["false"]},
        agent_timing={
            "issue-workflow-review-agent": {
                "parallel_run": 2,
                "issues": {"command": ["python3", str(script)]},
            }
        },
    )
    config = load_config(cfg_dir)
    shutdown = ShutdownController()

    async def stop_soon() -> None:
        await asyncio.sleep(0.15)
        shutdown.shutting_down = True

    stopper = asyncio.create_task(stop_soon())
    code = await run_supervisor(
        config,
        [config.agents["issue-workflow-review-agent"]],
        count=1,
        shutdown=shutdown,
        repo_root=temp_git_repo,
    )
    await stopper
    assert code == 0
    assert not marker.exists()


@pytest.mark.asyncio
async def test_chain_runs_steps_in_order(
    temp_git_repo: Path, fake_cli: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = tmp_path / "record.jsonl"
    monkeypatch.setenv("ORC_FAKE_RECORD", str(record))
    cfg_dir = temp_git_repo / ".orc"
    _write_chain_config(cfg_dir, fake_cli=fake_cli)
    config = load_config(cfg_dir)
    code = await run_supervisor(
        config, [config.agents["chain-ab"]], count=1, repo_root=temp_git_repo
    )
    assert code == 0
    lines = [json.loads(line) for line in record.read_text(encoding="utf-8").splitlines()]
    assert [row["argv"][0] for row in lines] == ["step-alpha", "step-beta"]
    wt = temp_git_repo / ".orc" / "worktrees"
    assert not any(wt.iterdir()) if wt.exists() else True


@pytest.mark.asyncio
async def test_chain_step_gate_skip_continues(
    temp_git_repo: Path, fake_cli: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = tmp_path / "record.jsonl"
    monkeypatch.setenv("ORC_FAKE_RECORD", str(record))
    cfg_dir = temp_git_repo / ".orc"
    _write_chain_config(
        cfg_dir,
        fake_cli=fake_cli,
        step_gates={"step-alpha": ["false"]},
    )
    config = load_config(cfg_dir)
    code = await run_supervisor(
        config, [config.agents["chain-ab"]], count=1, repo_root=temp_git_repo
    )
    assert code == 0
    lines = [json.loads(line) for line in record.read_text(encoding="utf-8").splitlines()]
    assert [row["argv"][0] for row in lines] == ["step-beta"]


@pytest.mark.asyncio
async def test_chain_composite_gate_miss_no_count(
    temp_git_repo: Path, fake_cli: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = tmp_path / "record.jsonl"
    monkeypatch.setenv("ORC_FAKE_RECORD", str(record))
    cfg_dir = temp_git_repo / ".orc"
    _write_chain_config(
        cfg_dir,
        fake_cli=fake_cli,
        composite_gate=["false"],
        gate_initial=0.05,
        gate_max=0.05,
    )
    config = load_config(cfg_dir)
    shutdown = ShutdownController()

    async def stop_soon() -> None:
        await asyncio.sleep(0.2)
        shutdown.shutting_down = True

    stopper = asyncio.create_task(stop_soon())
    code = await run_supervisor(
        config,
        [config.agents["chain-ab"]],
        count=1,
        shutdown=shutdown,
        repo_root=temp_git_repo,
    )
    await stopper
    assert code == 0
    assert not record.exists() or record.read_text(encoding="utf-8").strip() == ""


@pytest.mark.asyncio
async def test_chain_failure_continues_to_next_step(
    temp_git_repo: Path, fake_cli: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = tmp_path / "record.jsonl"
    monkeypatch.setenv("ORC_FAKE_RECORD", str(record))
    monkeypatch.setenv("ORC_FAKE_EXIT", "1")
    cfg_dir = temp_git_repo / ".orc"
    _write_chain_config(cfg_dir, fake_cli=fake_cli)
    config = load_config(cfg_dir)
    code = await run_supervisor(
        config, [config.agents["chain-ab"]], count=1, repo_root=temp_git_repo
    )
    assert code == 0
    lines = [json.loads(line) for line in record.read_text(encoding="utf-8").splitlines()]
    assert [row["argv"][0] for row in lines] == ["step-alpha", "step-beta"]


@pytest.mark.asyncio
async def test_chain_step_then_composite_cooldown(
    temp_git_repo: Path, fake_cli: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = tmp_path / "record.jsonl"
    monkeypatch.setenv("ORC_FAKE_RECORD", str(record))
    cfg_dir = temp_git_repo / ".orc"
    _write_chain_config(
        cfg_dir,
        fake_cli=fake_cli,
        step_cooldowns={"step-alpha": 0.15, "step-beta": 0.15},
        composite_cooldown=0.15,
    )
    config = load_config(cfg_dir)
    t0 = time.monotonic()
    code = await run_supervisor(
        config, [config.agents["chain-ab"]], count=1, repo_root=temp_git_repo
    )
    elapsed = time.monotonic() - t0
    assert code == 0
    # two step cooldowns after runs; composite cooldown after the pass still applies
    # before exit check — with count=1 we sleep composite cooldown after runs_done
    assert elapsed >= 0.4


@pytest.mark.asyncio
async def test_chain_count_is_one_full_pass(
    temp_git_repo: Path, fake_cli: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = tmp_path / "record.jsonl"
    monkeypatch.setenv("ORC_FAKE_RECORD", str(record))
    cfg_dir = temp_git_repo / ".orc"
    _write_chain_config(cfg_dir, fake_cli=fake_cli)
    config = load_config(cfg_dir)
    code = await run_supervisor(
        config, [config.agents["chain-ab"]], count=2, repo_root=temp_git_repo
    )
    assert code == 0
    lines = [json.loads(line) for line in record.read_text(encoding="utf-8").splitlines()]
    assert [row["argv"][0] for row in lines] == [
        "step-alpha",
        "step-beta",
        "step-alpha",
        "step-beta",
    ]


@pytest.mark.asyncio
async def test_chain_parallel_with_leaf(
    temp_git_repo: Path, fake_cli: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ORC_FAKE_DELAY", "0.2")
    record = tmp_path / "record.jsonl"
    monkeypatch.setenv("ORC_FAKE_RECORD", str(record))
    cfg_dir = temp_git_repo / ".orc"
    _write_chain_config(cfg_dir, fake_cli=fake_cli)
    config = load_config(cfg_dir)
    from agent_orc import supervisor as sup

    starts: dict[str, float] = {}
    real_run = sup.run_skill_once

    def timed_run(agent, *args, **kwargs):
        starts.setdefault(agent.skill, time.monotonic())
        return real_run(agent, *args, **kwargs)

    monkeypatch.setattr(sup, "run_skill_once", timed_run)
    code = await run_supervisor(
        config,
        [config.agents["chain-ab"], config.agents["solo-agent"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    skills = [
        json.loads(line)["argv"][0] for line in record.read_text(encoding="utf-8").splitlines()
    ]
    assert skills.count("solo-agent") == 1
    assert skills.count("step-alpha") == 1
    assert skills.count("step-beta") == 1
    # solo starts while the chain is still on its first step (overlap)
    assert "solo-agent" in starts and "step-alpha" in starts and "step-beta" in starts
    assert starts["solo-agent"] < starts["step-beta"]


@pytest.mark.asyncio
async def test_schedule_fires_count_times(
    temp_git_repo: Path, fake_cli: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = tmp_path / "record.jsonl"
    monkeypatch.setenv("ORC_FAKE_RECORD", str(record))
    cfg_dir = temp_git_repo / ".orc"
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=["project-planner-agent"],
        cooldown=0,
        stagger=0,
        schedule_poll=0.05,
        schedules={
            "every-minute": {
                "cron": "* * * * *",
                "agents": ["project-planner-agent"],
            }
        },
    )
    config = load_config(cfg_dir)
    from agent_orc import supervisor as sup

    ticks = [
        datetime(2026, 1, 1, 10, 0, 10, tzinfo=UTC),
        datetime(2026, 1, 1, 10, 1, 10, tzinfo=UTC),
        datetime(2026, 1, 1, 10, 2, 10, tzinfo=UTC),
    ]
    idx = {"i": 0}

    def fake_now(*_args: object, **_kwargs: object) -> datetime:
        i = min(idx["i"], len(ticks) - 1)
        idx["i"] += 1
        return ticks[i]

    monkeypatch.setattr(sup, "schedule_now", fake_now)
    code = await run_supervisor(
        config,
        [config.agents["project-planner-agent"]],
        count=2,
        repo_root=temp_git_repo,
    )
    assert code == 0
    lines = record.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2


@pytest.mark.asyncio
async def test_schedule_skips_missed_minutes_while_busy(
    temp_git_repo: Path, fake_cli: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Overrun: after a long run, only the current minute is considered (no catch-up)."""
    record = tmp_path / "record.jsonl"
    monkeypatch.setenv("ORC_FAKE_RECORD", str(record))
    monkeypatch.setenv("ORC_FAKE_DELAY", "0.2")
    cfg_dir = temp_git_repo / ".orc"
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=["project-planner-agent"],
        cooldown=0,
        stagger=0,
        schedule_poll=0.05,
        schedules={
            "every-minute": {
                "cron": "* * * * *",
                "agents": ["project-planner-agent"],
            }
        },
    )
    config = load_config(cfg_dir)
    from agent_orc import supervisor as sup

    # First due at :00; after the run, jump to :03 (minutes :01 and :02 were "missed").
    phase = {"n": 0}

    def fake_now(*_args: object, **_kwargs: object) -> datetime:
        if phase["n"] == 0:
            return datetime(2026, 1, 1, 10, 0, 5, tzinfo=UTC)
        return datetime(2026, 1, 1, 10, 3, 5, tzinfo=UTC)

    real_run = sup.run_skill_once

    def run_and_advance(agent, *args, **kwargs):
        phase["n"] = 1
        return real_run(agent, *args, **kwargs)

    monkeypatch.setattr(sup, "schedule_now", fake_now)
    monkeypatch.setattr(sup, "run_skill_once", run_and_advance)
    code = await run_supervisor(
        config,
        [config.agents["project-planner-agent"]],
        count=2,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert len(record.read_text(encoding="utf-8").strip().splitlines()) == 2


@pytest.mark.asyncio
async def test_schedule_not_due_does_not_run(
    temp_git_repo: Path, fake_cli: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = tmp_path / "record.jsonl"
    monkeypatch.setenv("ORC_FAKE_RECORD", str(record))
    cfg_dir = temp_git_repo / ".orc"
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=["project-planner-agent"],
        cooldown=0,
        stagger=0,
        schedule_poll=0.05,
        schedules={
            "morning": {
                "cron": "0 8 * * *",
                "agents": ["project-planner-agent"],
            }
        },
    )
    config = load_config(cfg_dir)
    from agent_orc import supervisor as sup

    monkeypatch.setattr(
        sup,
        "schedule_now",
        lambda *_a, **_k: datetime(2026, 1, 1, 10, 30, 0, tzinfo=UTC),
    )
    shutdown = ShutdownController()

    async def stop() -> None:
        await asyncio.sleep(0.25)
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
    await stop()
    assert await asyncio.wait_for(task, timeout=3) == 0
    assert not record.exists() or not record.read_text(encoding="utf-8").strip()


@pytest.mark.asyncio
async def test_schedule_gate_miss_does_not_count(
    temp_git_repo: Path, fake_cli: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = tmp_path / "record.jsonl"
    monkeypatch.setenv("ORC_FAKE_RECORD", str(record))
    cfg_dir = temp_git_repo / ".orc"
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=["project-planner-agent"],
        cooldown=0,
        stagger=0,
        schedule_poll=0.05,
        gates={"project-planner-agent": ["false"]},
        schedules={
            "every-minute": {
                "cron": "* * * * *",
                "agents": ["project-planner-agent"],
            }
        },
    )
    config = load_config(cfg_dir)
    from agent_orc import supervisor as sup

    minutes = [
        datetime(2026, 1, 1, 10, 0, 5, tzinfo=UTC),
        datetime(2026, 1, 1, 10, 1, 5, tzinfo=UTC),
        datetime(2026, 1, 1, 10, 2, 5, tzinfo=UTC),
    ]
    idx = {"i": 0}

    def fake_now(*_args: object, **_kwargs: object) -> datetime:
        i = min(idx["i"], len(minutes) - 1)
        idx["i"] += 1
        return minutes[i]

    monkeypatch.setattr(sup, "schedule_now", fake_now)
    shutdown = ShutdownController()

    async def stop() -> None:
        await asyncio.sleep(0.35)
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
    await stop()
    assert await asyncio.wait_for(task, timeout=3) == 0
    assert not record.exists() or not record.read_text(encoding="utf-8").strip()


@pytest.mark.asyncio
async def test_scheduled_and_recurring_together(
    temp_git_repo: Path, fake_cli: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = tmp_path / "record.jsonl"
    monkeypatch.setenv("ORC_FAKE_RECORD", str(record))
    cfg_dir = temp_git_repo / ".orc"
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=["project-planner-agent", "issue-workflow-review-agent"],
        cooldown=0,
        stagger=0,
        schedule_poll=0.05,
        schedules={
            "every-minute": {
                "cron": "* * * * *",
                "agents": ["project-planner-agent"],
            }
        },
    )
    config = load_config(cfg_dir)
    from agent_orc import supervisor as sup

    monkeypatch.setattr(
        sup,
        "schedule_now",
        lambda *_a, **_k: datetime(2026, 1, 1, 10, 0, 5, tzinfo=UTC),
    )
    code = await run_supervisor(
        config,
        [
            config.agents["project-planner-agent"],
            config.agents["issue-workflow-review-agent"],
        ],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    skills = [
        json.loads(line)["argv"][0] for line in record.read_text(encoding="utf-8").splitlines()
    ]
    assert skills.count("project-planner-agent") == 1
    assert skills.count("issue-workflow-review-agent") == 1


@pytest.mark.asyncio
async def test_cmd_continues_on_exit_8_in_same_worktree(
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
    config.providers["fake"] = ["cmd", "-p", "{prompt}", "--yolo", "--no-session"]

    calls: list[tuple[str, Path]] = []
    exit_codes = [8, 8, 0]

    def fake_run_skill_once(running, _cfg, *, workdir: Path, **_kwargs) -> int:
        calls.append((running.prompt, workdir))
        (workdir / "progress.txt").write_text(f"step-{len(calls)}", encoding="utf-8")
        return exit_codes[len(calls) - 1]

    from agent_orc import supervisor as sup

    monkeypatch.setattr(sup, "run_skill_once", fake_run_skill_once)
    code = await run_supervisor(
        config,
        [config.agents["project-planner-agent"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert len(calls) == 3
    assert {wt for _, wt in calls} == {calls[0][1]}
    assert not calls[0][0].startswith("Continuation")
    assert calls[1][0].startswith("Continuation (iteration 2/5):")
    assert calls[2][0].startswith("Continuation (iteration 3/5):")


@pytest.mark.asyncio
async def test_cmd_continuation_caps_at_5_iterations(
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
    config.providers["fake"] = ["cmd", "-p", "{prompt}", "--yolo", "--no-session"]

    calls: list[str] = []

    def fake_run_skill_once(running, _cfg, *, workdir: Path, **_kwargs) -> int:
        calls.append(running.prompt)
        (workdir / "progress.txt").write_text(f"step-{len(calls)}", encoding="utf-8")
        return 8

    from agent_orc import supervisor as sup

    monkeypatch.setattr(sup, "run_skill_once", fake_run_skill_once)
    code = await run_supervisor(
        config,
        [config.agents["project-planner-agent"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert len(calls) == 5
    assert calls[-1].startswith("Continuation (iteration 5/5):")


@pytest.mark.asyncio
async def test_commandcode_continues_on_exit_8_in_same_worktree(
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
    config.providers["fake"] = ["commandcode", "-p", "{prompt}", "--yolo"]

    calls: list[tuple[str, Path]] = []
    exit_codes = [8, 0]

    def fake_run_skill_once(running, _cfg, *, workdir: Path, **_kwargs) -> int:
        calls.append((running.prompt, workdir))
        return exit_codes[len(calls) - 1]

    from agent_orc import supervisor as sup

    monkeypatch.setattr(sup, "run_skill_once", fake_run_skill_once)
    code = await run_supervisor(
        config,
        [config.agents["project-planner-agent"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert len(calls) == 2
    assert {wt for _, wt in calls} == {calls[0][1]}
    assert calls[1][0].startswith("Continuation (iteration 2/5):")


@pytest.mark.asyncio
async def test_cmd_respects_orchestrator_max_continuations_10(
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
    config.orchestrator.max_continuations = 10
    config.providers["fake"] = ["commandcode", "-p", "{prompt}", "--yolo"]

    calls: list[str] = []

    def fake_run_skill_once(running, _cfg, *, workdir: Path, **_kwargs) -> int:
        calls.append(running.prompt)
        (workdir / "progress.txt").write_text(f"step-{len(calls)}", encoding="utf-8")
        return 8

    from agent_orc import supervisor as sup

    monkeypatch.setattr(sup, "run_skill_once", fake_run_skill_once)
    code = await run_supervisor(
        config,
        [config.agents["project-planner-agent"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert len(calls) == 11
    assert calls[-1].startswith("Continuation (iteration 11/11):")


@pytest.mark.asyncio
async def test_cmd_agent_max_continuations_zero_disables_retry(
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
    config.orchestrator.max_continuations = 10
    config.agents["project-planner-agent"].max_continuations = 0
    config.providers["fake"] = ["commandcode", "-p", "{prompt}", "--yolo"]

    calls: list[str] = []

    def fake_run_skill_once(running, _cfg, **_kwargs) -> int:
        calls.append(running.prompt)
        return 8

    from agent_orc import supervisor as sup

    monkeypatch.setattr(sup, "run_skill_once", fake_run_skill_once)
    code = await run_supervisor(
        config,
        [config.agents["project-planner-agent"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_cmd_bails_after_no_progress_limit(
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
    config.providers["fake"] = ["commandcode", "-p", "{prompt}", "--yolo"]

    calls: list[str] = []

    def fake_run_skill_once(running, _cfg, **_kwargs) -> int:
        calls.append(running.prompt)
        return 8

    from agent_orc import supervisor as sup

    monkeypatch.setattr(sup, "run_skill_once", fake_run_skill_once)
    code = await run_supervisor(
        config,
        [config.agents["project-planner-agent"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_cmd_no_progress_streak_resets_on_worktree_change(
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
    config.orchestrator.max_continuations = 10
    config.orchestrator.max_no_progress_continuations = 2
    config.providers["fake"] = ["commandcode", "-p", "{prompt}", "--yolo"]

    calls: list[str] = []

    def fake_run_skill_once(running, _cfg, *, workdir: Path, **_kwargs) -> int:
        calls.append(running.prompt)
        if len(calls) == 2:
            (workdir / "progress.txt").write_text("changed", encoding="utf-8")
        return 8

    from agent_orc import supervisor as sup

    monkeypatch.setattr(sup, "run_skill_once", fake_run_skill_once)
    code = await run_supervisor(
        config,
        [config.agents["project-planner-agent"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert len(calls) == 4


@pytest.mark.asyncio
async def test_cmd_no_progress_detects_edit_to_already_dirty_file(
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
    config.orchestrator.max_continuations = 10
    config.orchestrator.max_no_progress_continuations = 2
    config.providers["fake"] = ["commandcode", "-p", "{prompt}", "--yolo"]

    calls: list[str] = []

    def fake_run_skill_once(running, _cfg, *, workdir: Path, **_kwargs) -> int:
        calls.append(running.prompt)
        readme = workdir / "README.md"
        if len(calls) == 1:
            readme.write_text("v1\n", encoding="utf-8")
        elif len(calls) == 2:
            readme.write_text("v2\n", encoding="utf-8")
        return 8

    from agent_orc import supervisor as sup

    monkeypatch.setattr(sup, "run_skill_once", fake_run_skill_once)
    code = await run_supervisor(
        config,
        [config.agents["project-planner-agent"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert len(calls) == 4


@pytest.mark.asyncio
async def test_cmd_no_progress_ignores_gitignored_files(
    temp_git_repo: Path, fake_cli: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    (temp_git_repo / ".gitignore").write_text("ignored.log\n", encoding="utf-8")
    subprocess.run(["git", "add", ".gitignore"], cwd=str(temp_git_repo), check=True)
    subprocess.run(
        ["git", "commit", "-m", "ignore log"],
        cwd=str(temp_git_repo),
        check=True,
        capture_output=True,
    )

    cfg_dir = temp_git_repo / ".orc"
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=["project-planner-agent"],
        cooldown=0,
        stagger=0,
    )
    config = load_config(cfg_dir)
    config.orchestrator.max_continuations = 10
    config.orchestrator.max_no_progress_continuations = 1
    config.providers["fake"] = ["commandcode", "-p", "{prompt}", "--yolo"]

    calls: list[str] = []

    def fake_run_skill_once(running, _cfg, *, workdir: Path, **_kwargs) -> int:
        calls.append(running.prompt)
        (workdir / "ignored.log").write_text(f"noise-{len(calls)}\n", encoding="utf-8")
        return 8

    from agent_orc import supervisor as sup

    monkeypatch.setattr(sup, "run_skill_once", fake_run_skill_once)
    code = await run_supervisor(
        config,
        [config.agents["project-planner-agent"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_cmd_no_progress_zero_disables_bailout(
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
    config.agents["project-planner-agent"].max_no_progress_continuations = 0
    config.providers["fake"] = ["commandcode", "-p", "{prompt}", "--yolo"]

    calls: list[str] = []

    def fake_run_skill_once(running, _cfg, **_kwargs) -> int:
        calls.append(running.prompt)
        return 8

    from agent_orc import supervisor as sup

    monkeypatch.setattr(sup, "run_skill_once", fake_run_skill_once)
    code = await run_supervisor(
        config,
        [config.agents["project-planner-agent"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert len(calls) == 5


@pytest.mark.asyncio
async def test_unfinished_worktree_is_preserved_and_resumed(
    temp_git_repo: Path, fake_cli: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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

    seen: list[Path] = []

    def leave_wip(running, _cfg, *, workdir: Path, **_kwargs) -> int:
        seen.append(workdir)
        (workdir / "WIP.txt").write_text("keep me\n", encoding="utf-8")
        return 1

    from agent_orc import supervisor as sup

    monkeypatch.setattr(sup, "run_skill_once", leave_wip)
    code = await run_supervisor(
        config,
        [config.agents["project-planner-agent"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert len(seen) == 1
    kept = seen[0]
    assert (kept / "WIP.txt").read_text(encoding="utf-8") == "keep me\n"

    resumed: list[Path] = []

    def finish(running, _cfg, *, workdir: Path, **_kwargs) -> int:
        resumed.append(workdir)
        assert (workdir / "WIP.txt").read_text(encoding="utf-8") == "keep me\n"
        assert running.prompt.startswith("Continuation: the previous run stopped")
        (workdir / "WIP.txt").unlink()
        return 0

    monkeypatch.setattr(sup, "run_skill_once", finish)
    code = await run_supervisor(
        config,
        [config.agents["project-planner-agent"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert resumed == [kept]
    assert not kept.exists()


@pytest.mark.asyncio
async def test_preserve_unfinished_work_false_deletes_dirty_worktree(
    temp_git_repo: Path, fake_cli: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_dir = temp_git_repo / ".orc"
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=["project-planner-agent"],
        cooldown=0,
        stagger=0,
        preserve_unfinished_work=False,
    )
    config = load_config(cfg_dir)
    seen: list[Path] = []

    def leave_wip(running, _cfg, *, workdir: Path, **_kwargs) -> int:
        seen.append(workdir)
        (workdir / "WIP.txt").write_text("drop me\n", encoding="utf-8")
        return 1

    from agent_orc import supervisor as sup

    monkeypatch.setattr(sup, "run_skill_once", leave_wip)
    code = await run_supervisor(
        config,
        [config.agents["project-planner-agent"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert seen and not seen[0].exists()


@pytest.mark.asyncio
async def test_resume_restores_claimed_issue(
    temp_git_repo: Path, fake_cli: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_dir = temp_git_repo / ".orc"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    script = temp_git_repo / "list_issues.py"
    script.write_text(
        "from pathlib import Path\n"
        "marker = Path('issue-list-pass')\n"
        "n = int(marker.read_text()) if marker.exists() else 0\n"
        "marker.write_text(str(n + 1))\n"
        'print(\'[{"number": 12}, {"number": 13}]\' if n == 0 else '
        '\'[{"number": 13}, {"number": 12}]\')\n',
        encoding="utf-8",
    )
    (cfg_dir / "config.yaml").write_text(
        yaml.dump(
            {
                "orchestrator": {
                    "cooldown_seconds": 0,
                    "stagger_seconds": 0,
                    "worktrees_dir": ".orc/worktrees",
                    "logs_dir": ".orc/logs",
                    "pull_before_run": False,
                    "preserve_unfinished_work": True,
                },
                "providers": {"fake": {"command": ["python3", str(fake_cli), "{skill}"]}},
                "agents": {
                    "review-step": {
                        "skill": "review-step",
                        "provider": "fake",
                        "enabled": True,
                        "prompt": "issue {issue}",
                        "issues": {"command": ["python3", str(script)]},
                    },
                    "review-chain": {
                        "enabled": True,
                        "chain": ["review-step"],
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    config = load_config(cfg_dir)
    issues: list[str] = []

    def leave_wip(running, _cfg, *, workdir: Path, issue: str, **_kwargs) -> int:
        issues.append(issue)
        (workdir / "WIP.txt").write_text("keep me\n", encoding="utf-8")
        return 1

    from agent_orc import supervisor as sup

    monkeypatch.setattr(sup, "run_skill_once", leave_wip)
    code = await run_supervisor(
        config,
        [config.agents["review-chain"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert issues == ["12"]

    def finish(running, _cfg, *, workdir: Path, issue: str, **_kwargs) -> int:
        issues.append(issue)
        assert (workdir / "WIP.txt").read_text(encoding="utf-8") == "keep me\n"
        assert "issue 12" in running.prompt
        (workdir / "WIP.txt").unlink()
        return 0

    monkeypatch.setattr(sup, "run_skill_once", finish)
    code = await run_supervisor(
        config,
        [config.agents["review-chain"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert issues == ["12", "12"]


@pytest.mark.asyncio
async def test_schedule_resumes_unfinished_worktree_at_start(
    temp_git_repo: Path, fake_cli: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_orc.worktree import create_worktree, write_resume_issue

    cfg_dir = temp_git_repo / ".orc"
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=["project-planner-agent"],
        cooldown=0,
        stagger=0,
        schedule_poll=0.05,
        preserve_unfinished_work=True,
        schedules={
            "later": {
                "cron": "0 0 2 1 *",
                "agents": ["project-planner-agent"],
            }
        },
    )
    config = load_config(cfg_dir)
    wt_dir = temp_git_repo / ".orc" / "worktrees"
    session = create_worktree(temp_git_repo, wt_dir, "later-project-planner-agent-1")
    (session.path / "WIP.txt").write_text("keep me\n", encoding="utf-8")
    write_resume_issue(session, "none")

    from agent_orc import supervisor as sup

    monkeypatch.setattr(
        sup,
        "schedule_now",
        lambda *_a, **_k: datetime(2027, 1, 1, 10, 0, tzinfo=UTC),
    )
    resumed: list[Path] = []

    def finish(running, _cfg, *, workdir: Path, **_kwargs) -> int:
        resumed.append(workdir)
        assert (workdir / "WIP.txt").read_text(encoding="utf-8") == "keep me\n"
        assert running.prompt.startswith("Continuation: the previous run stopped")
        (workdir / "WIP.txt").unlink()
        return 0

    monkeypatch.setattr(sup, "run_skill_once", finish)
    code = await run_supervisor(
        config,
        [config.agents["project-planner-agent"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert resumed == [session.path]
    assert not session.path.exists()


def _write_issue_list_script(repo_root: Path, payload: str, *, fail: bool = False) -> Path:
    script = repo_root / "list_issues.py"
    if fail:
        script.write_text(
            "import sys\nprint('gh failed', file=sys.stderr)\nsys.exit(1)\n",
            encoding="utf-8",
        )
    else:
        script.write_text(f"print({payload!r})\n", encoding="utf-8")
    return script


@pytest.mark.asyncio
async def test_stale_resume_issue_discarded_for_chain_step(
    temp_git_repo: Path, fake_cli: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_orc import supervisor as sup
    from agent_orc.worktree import create_worktree, write_resume_issue

    cfg_dir = temp_git_repo / ".orc"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    script = _write_issue_list_script(temp_git_repo, '[{"number": 20}]')
    (cfg_dir / "config.yaml").write_text(
        yaml.dump(
            {
                "orchestrator": {
                    "cooldown_seconds": 0,
                    "stagger_seconds": 0,
                    "worktrees_dir": ".orc/worktrees",
                    "logs_dir": ".orc/logs",
                    "pull_before_run": False,
                    "preserve_unfinished_work": True,
                },
                "providers": {"fake": {"command": ["python3", str(fake_cli), "{skill}"]}},
                "agents": {
                    "review-step": {
                        "skill": "review-step",
                        "provider": "fake",
                        "enabled": True,
                        "prompt": "issue {issue}",
                        "issues": {"command": ["python3", str(script)]},
                    },
                    "review-chain": {"enabled": True, "chain": ["review-step"]},
                },
            }
        ),
        encoding="utf-8",
    )
    config = load_config(cfg_dir)
    wt_dir = temp_git_repo / ".orc" / "worktrees"
    wt_key = sup.chain_step_worktree_key("review-chain", 1, 0, "review-chain:review-step")
    stale = create_worktree(temp_git_repo, wt_dir, wt_key)
    (stale.path / "STALE.txt").write_text("old\n", encoding="utf-8")
    write_resume_issue(stale, "12")

    seen: list[tuple[Path, str]] = []

    def run_fresh(running, _cfg, *, workdir: Path, issue: str, **_kwargs) -> int:
        seen.append((workdir, issue))
        assert not running.prompt.startswith("Continuation:")
        return 0

    monkeypatch.setattr(sup, "run_skill_once", run_fresh)
    code = await run_supervisor(
        config,
        [config.agents["review-chain"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert not stale.path.exists()
    assert len(seen) == 1
    assert seen[0][0] != stale.path
    assert seen[0][1] == "20"


@pytest.mark.asyncio
async def test_stale_resume_issue_discarded_for_parallel_leaf(
    temp_git_repo: Path, fake_cli: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_orc import supervisor as sup
    from agent_orc.worktree import create_worktree, write_resume_issue

    cfg_dir = temp_git_repo / ".orc"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    script = _write_issue_list_script(temp_git_repo, '[{"number": 31}, {"number": 32}]')
    (cfg_dir / "config.yaml").write_text(
        yaml.dump(
            {
                "orchestrator": {
                    "cooldown_seconds": 0,
                    "stagger_seconds": 0,
                    "worktrees_dir": ".orc/worktrees",
                    "logs_dir": ".orc/logs",
                    "pull_before_run": False,
                    "preserve_unfinished_work": True,
                },
                "providers": {"fake": {"command": ["python3", str(fake_cli), "{skill}"]}},
                "agents": {
                    "worker": {
                        "skill": "worker",
                        "provider": "fake",
                        "enabled": True,
                        "parallel_run": 2,
                        "prompt": "issue {issue}",
                        "issues": {"command": ["python3", str(script)]},
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    config = load_config(cfg_dir)
    wt_dir = temp_git_repo / ".orc" / "worktrees"
    stale = create_worktree(temp_git_repo, wt_dir, "worker-1")
    (stale.path / "STALE.txt").write_text("old\n", encoding="utf-8")
    write_resume_issue(stale, "12")

    seen: list[tuple[int, str, Path]] = []
    barrier = threading.Barrier(2, timeout=5)

    def run_worker(running, _cfg, *, workdir: Path, parallel_id: int, issue: str, **_kwargs) -> int:
        seen.append((parallel_id, issue, workdir))
        barrier.wait()
        return 0

    monkeypatch.setattr(sup, "run_skill_once", run_worker)
    code = await run_supervisor(
        config,
        [config.agents["worker"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert not stale.path.exists()
    assert sorted(issue for _pid, issue, _path in seen) == ["31", "32"]
    assert all(path != stale.path for _pid, _issue, path in seen)


@pytest.mark.asyncio
async def test_stale_resume_issue_with_empty_candidates_discards_and_skips(
    temp_git_repo: Path, fake_cli: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_orc import supervisor as sup
    from agent_orc.worktree import create_worktree, write_resume_issue

    cfg_dir = temp_git_repo / ".orc"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    script = _write_issue_list_script(temp_git_repo, "[]")
    (cfg_dir / "config.yaml").write_text(
        yaml.dump(
            {
                "orchestrator": {
                    "cooldown_seconds": 0,
                    "stagger_seconds": 0,
                    "worktrees_dir": ".orc/worktrees",
                    "logs_dir": ".orc/logs",
                    "pull_before_run": False,
                    "preserve_unfinished_work": True,
                },
                "providers": {"fake": {"command": ["python3", str(fake_cli), "{skill}"]}},
                "agents": {
                    "review-step": {
                        "skill": "review-step",
                        "provider": "fake",
                        "enabled": True,
                        "prompt": "issue {issue}",
                        "issues": {"command": ["python3", str(script)]},
                    },
                    "review-chain": {"enabled": True, "chain": ["review-step"]},
                },
            }
        ),
        encoding="utf-8",
    )
    config = load_config(cfg_dir)
    wt_dir = temp_git_repo / ".orc" / "worktrees"
    wt_key = sup.chain_step_worktree_key("review-chain", 1, 0, "review-chain:review-step")
    stale = create_worktree(temp_git_repo, wt_dir, wt_key)
    (stale.path / "STALE.txt").write_text("old\n", encoding="utf-8")
    write_resume_issue(stale, "12")

    calls: list[Path] = []

    def should_not_run(_running, _cfg, *, workdir: Path, **_kwargs) -> int:
        calls.append(workdir)
        return 0

    monkeypatch.setattr(sup, "run_skill_once", should_not_run)
    code = await run_supervisor(
        config,
        [config.agents["review-chain"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert calls == []
    assert not stale.path.exists()


@pytest.mark.asyncio
async def test_issue_list_error_preserves_worktree_on_claim_and_schedule_start(
    temp_git_repo: Path, fake_cli: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_orc import supervisor as sup
    from agent_orc.worktree import create_worktree, write_resume_issue

    cfg_dir = temp_git_repo / ".orc"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    script = _write_issue_list_script(temp_git_repo, "[]", fail=True)
    (cfg_dir / "config.yaml").write_text(
        yaml.dump(
            {
                "orchestrator": {
                    "cooldown_seconds": 0,
                    "stagger_seconds": 0,
                    "schedule_poll_seconds": 0.05,
                    "worktrees_dir": ".orc/worktrees",
                    "logs_dir": ".orc/logs",
                    "pull_before_run": False,
                    "preserve_unfinished_work": True,
                },
                "providers": {"fake": {"command": ["python3", str(fake_cli), "{skill}"]}},
                "agents": {
                    "review-step": {
                        "skill": "review-step",
                        "provider": "fake",
                        "enabled": True,
                        "prompt": "issue {issue}",
                        "issues": {"command": ["python3", str(script)]},
                    },
                    "review-chain": {"enabled": True, "chain": ["review-step"]},
                },
                "schedules": {
                    "later": {"cron": "0 0 2 1 *", "agents": ["review-chain"]},
                },
            }
        ),
        encoding="utf-8",
    )
    config = load_config(cfg_dir)
    wt_dir = temp_git_repo / ".orc" / "worktrees"
    wt_key = sup.chain_step_worktree_key("review-chain", 1, 0, "review-chain:review-step")
    kept = create_worktree(temp_git_repo, wt_dir, wt_key)
    (kept.path / "WIP.txt").write_text("keep\n", encoding="utf-8")
    write_resume_issue(kept, "12")

    # Recurring claim path: error preserves worktree.
    config_recurring = load_config(cfg_dir)
    config_recurring.schedules = {}
    calls: list[Path] = []
    monkeypatch.setattr(sup, "run_skill_once", lambda *_a, **_k: calls.append(kept.path) or 0)
    code = await run_supervisor(
        config_recurring,
        [config_recurring.agents["review-chain"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert calls == []
    assert kept.path.exists()

    # Schedule startup check: error preserves worktree and does not wake off-schedule.
    monkeypatch.setattr(
        sup,
        "schedule_now",
        lambda *_a, **_k: datetime(2027, 1, 1, 10, 0, tzinfo=UTC),
    )
    shutdown = ShutdownController()
    task = asyncio.create_task(
        run_supervisor(
            config,
            [config.agents["review-chain"]],
            count=1,
            shutdown=shutdown,
            repo_root=temp_git_repo,
        )
    )
    await asyncio.sleep(0.15)
    shutdown.force_shutdown()
    await asyncio.wait_for(task, timeout=3)
    assert calls == []
    assert kept.path.exists()


@pytest.mark.asyncio
async def test_schedule_with_stale_issue_discards_and_does_not_wake(
    temp_git_repo: Path, fake_cli: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_orc import supervisor as sup
    from agent_orc.worktree import create_worktree, write_resume_issue

    cfg_dir = temp_git_repo / ".orc"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    script = _write_issue_list_script(temp_git_repo, '[{"number": 99}]')
    (cfg_dir / "config.yaml").write_text(
        yaml.dump(
            {
                "orchestrator": {
                    "cooldown_seconds": 0,
                    "stagger_seconds": 0,
                    "schedule_poll_seconds": 0.05,
                    "worktrees_dir": ".orc/worktrees",
                    "logs_dir": ".orc/logs",
                    "pull_before_run": False,
                    "preserve_unfinished_work": True,
                },
                "providers": {"fake": {"command": ["python3", str(fake_cli), "{skill}"]}},
                "agents": {
                    "review-step": {
                        "skill": "review-step",
                        "provider": "fake",
                        "enabled": True,
                        "prompt": "issue {issue}",
                        "issues": {"command": ["python3", str(script)]},
                    },
                    "review-chain": {"enabled": True, "chain": ["review-step"]},
                },
                "schedules": {
                    "later": {"cron": "0 0 2 1 *", "agents": ["review-chain"]},
                },
            }
        ),
        encoding="utf-8",
    )
    config = load_config(cfg_dir)
    wt_dir = temp_git_repo / ".orc" / "worktrees"
    wt_key = sup.chain_step_worktree_key("review-chain", 1, 0, "review-chain:review-step")
    stale = create_worktree(temp_git_repo, wt_dir, wt_key)
    (stale.path / "STALE.txt").write_text("old\n", encoding="utf-8")
    write_resume_issue(stale, "12")

    monkeypatch.setattr(
        sup,
        "schedule_now",
        lambda *_a, **_k: datetime(2027, 1, 1, 10, 0, tzinfo=UTC),
    )
    calls: list[Path] = []
    monkeypatch.setattr(sup, "run_skill_once", lambda *_a, **_k: calls.append(stale.path) or 0)
    shutdown = ShutdownController()
    task = asyncio.create_task(
        run_supervisor(
            config,
            [config.agents["review-chain"]],
            count=1,
            shutdown=shutdown,
            repo_root=temp_git_repo,
        )
    )
    await asyncio.sleep(0.15)
    shutdown.force_shutdown()
    await asyncio.wait_for(task, timeout=3)
    assert calls == []
    assert not stale.path.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["uncommitted", "local_commit"])
async def test_resumed_clean_no_progress_run_deletes_worktree(
    temp_git_repo: Path, fake_cli: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    import subprocess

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
    config = load_config(cfg_dir)
    wt_dir = temp_git_repo / ".orc" / "worktrees"
    session = create_worktree(temp_git_repo, wt_dir, "project-planner-agent-1")
    if kind == "uncommitted":
        (session.path / "DONE.txt").write_text("already merged\n", encoding="utf-8")
    else:
        (session.path / "README.md").write_text("squash merged\n", encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=str(session.path), check=True, capture_output=True)
        subprocess.run(
            ["git", "commit", "-m", "local commit"],
            cwd=str(session.path),
            check=True,
            capture_output=True,
        )
    write_resume_issue(session, "none")

    seen: list[Path] = []

    def noop_done(running, _cfg, *, workdir: Path, **_kwargs) -> int:
        seen.append(workdir)
        assert "already resolved" in running.prompt
        return 0

    monkeypatch.setattr(sup, "run_skill_once", noop_done)
    code = await run_supervisor(
        config,
        [config.agents["project-planner-agent"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert seen == [session.path]
    assert not session.path.exists()

    # Next run starts in a fresh worktree rather than looping on the deleted one.
    code = await run_supervisor(
        config,
        [config.agents["project-planner-agent"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert len(seen) == 2
    assert seen[1] != session.path


@pytest.mark.asyncio
async def test_resumed_run_with_progress_preserves_and_refreshes_updated_at(
    temp_git_repo: Path, fake_cli: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import timedelta

    from agent_orc import supervisor as sup
    from agent_orc.worktree import create_worktree, read_resume_updated_at, write_resume_issue

    cfg_dir = temp_git_repo / ".orc"
    wt_dir = temp_git_repo / ".orc" / "worktrees"
    old_ts = datetime.now(UTC) - timedelta(hours=1)

    # Default (preserve_on_exit_zero=False): exit 1 with progress preserves & refreshes.
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=["project-planner-agent"],
        cooldown=0,
        stagger=0,
        preserve_unfinished_work=True,
    )
    config = load_config(cfg_dir)
    session = create_worktree(temp_git_repo, wt_dir, "project-planner-agent-1")
    (session.path / "WIP.txt").write_text("part 1\n", encoding="utf-8")
    write_resume_issue(session, "none", updated_at=old_ts)

    def make_progress_fail(_running, _cfg, *, workdir: Path, **_kwargs) -> int:
        (workdir / "WIP.txt").write_text("part 2\n", encoding="utf-8")
        return 1

    monkeypatch.setattr(sup, "run_skill_once", make_progress_fail)
    code = await run_supervisor(
        config,
        [config.agents["project-planner-agent"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert session.path.exists()
    refreshed = read_resume_updated_at(session)
    assert refreshed is not None and refreshed > old_ts

    # Default (preserve_on_exit_zero=False): exit 0 with progress deletes (run finished cleanly).
    def make_progress_ok(_running, _cfg, *, workdir: Path, **_kwargs) -> int:
        (workdir / "WIP.txt").write_text("part 3\n", encoding="utf-8")
        return 0

    monkeypatch.setattr(sup, "run_skill_once", make_progress_ok)
    code = await run_supervisor(
        config,
        [config.agents["project-planner-agent"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert not session.path.exists()

    # Opt-in preserve_on_exit_zero=True: exit 0 with progress preserves & refreshes.
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=["project-planner-agent"],
        cooldown=0,
        stagger=0,
        preserve_unfinished_work=True,
        preserve_on_exit_zero=True,
    )
    config_opt_in = load_config(cfg_dir)
    session2 = create_worktree(temp_git_repo, wt_dir, "project-planner-agent-1")
    (session2.path / "WIP.txt").write_text("part 1\n", encoding="utf-8")
    write_resume_issue(session2, "none", updated_at=old_ts)

    monkeypatch.setattr(sup, "run_skill_once", make_progress_ok)
    code = await run_supervisor(
        config_opt_in,
        [config_opt_in.agents["project-planner-agent"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert session2.path.exists()
    refreshed2 = read_resume_updated_at(session2)
    assert refreshed2 is not None and refreshed2 > old_ts


@pytest.mark.asyncio
async def test_resumed_nonzero_noop_preserves_without_refreshing_updated_at(
    temp_git_repo: Path, fake_cli: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import timedelta

    from agent_orc import supervisor as sup
    from agent_orc.worktree import create_worktree, read_resume_updated_at, write_resume_issue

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
    wt_dir = temp_git_repo / ".orc" / "worktrees"
    session = create_worktree(temp_git_repo, wt_dir, "project-planner-agent-1")
    (session.path / "WIP.txt").write_text("still broken\n", encoding="utf-8")
    old_ts = datetime.now(UTC) - timedelta(hours=1)
    write_resume_issue(session, "none", updated_at=old_ts)

    monkeypatch.setattr(sup, "run_skill_once", lambda *_a, **_k: 1)
    code = await run_supervisor(
        config,
        [config.agents["project-planner-agent"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert session.path.exists()
    assert read_resume_updated_at(session) == old_ts


@pytest.mark.asyncio
async def test_resumed_interrupted_noop_preserves_worktree(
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
    config = load_config(cfg_dir)
    wt_dir = temp_git_repo / ".orc" / "worktrees"
    session = create_worktree(temp_git_repo, wt_dir, "project-planner-agent-1")
    (session.path / "WIP.txt").write_text("interrupted\n", encoding="utf-8")
    write_resume_issue(session, "none")

    shutdown = ShutdownController()

    def interrupted(_running, _cfg, **_kwargs) -> int:
        shutdown.shutting_down = True
        return 0

    monkeypatch.setattr(sup, "run_skill_once", interrupted)
    code = await run_supervisor(
        config,
        [config.agents["project-planner-agent"]],
        count=1,
        shutdown=shutdown,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert session.path.exists()


@pytest.mark.asyncio
async def test_expired_worktree_discarded_for_recurring_and_scheduled(
    temp_git_repo: Path, fake_cli: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import timedelta

    from agent_orc import supervisor as sup
    from agent_orc.worktree import create_worktree, write_resume_issue

    cfg_dir = temp_git_repo / ".orc"
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=["project-planner-agent"],
        cooldown=0,
        stagger=0,
        schedule_poll=0.05,
        preserve_unfinished_work=True,
        resume_max_age_seconds=3600,
    )
    config = load_config(cfg_dir)
    wt_dir = temp_git_repo / ".orc" / "worktrees"
    expired = create_worktree(temp_git_repo, wt_dir, "project-planner-agent-1")
    (expired.path / "OLD.txt").write_text("expired\n", encoding="utf-8")
    write_resume_issue(expired, "none", updated_at=datetime.now(UTC) - timedelta(hours=2))

    seen: list[Path] = []

    def fresh_run(running, _cfg, *, workdir: Path, **_kwargs) -> int:
        seen.append(workdir)
        assert not running.prompt.startswith("Continuation:")
        return 0

    monkeypatch.setattr(sup, "run_skill_once", fresh_run)
    code = await run_supervisor(
        config,
        [config.agents["project-planner-agent"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert not expired.path.exists()
    assert seen and seen[0] != expired.path

    # Scheduled slot with expired worktree discards it and does not wake off-schedule.
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=["project-planner-agent"],
        cooldown=0,
        stagger=0,
        schedule_poll=0.05,
        preserve_unfinished_work=True,
        resume_max_age_seconds=3600,
        schedules={"later": {"cron": "0 0 2 1 *", "agents": ["project-planner-agent"]}},
    )
    sched_config = load_config(cfg_dir)
    sched_expired = create_worktree(temp_git_repo, wt_dir, "later-project-planner-agent-1")
    (sched_expired.path / "OLD.txt").write_text("expired\n", encoding="utf-8")
    write_resume_issue(sched_expired, "none", updated_at=datetime.now(UTC) - timedelta(hours=2))

    monkeypatch.setattr(
        sup,
        "schedule_now",
        lambda *_a, **_k: datetime(2027, 1, 1, 10, 0, tzinfo=UTC),
    )
    seen.clear()
    shutdown = ShutdownController()
    task = asyncio.create_task(
        run_supervisor(
            sched_config,
            [sched_config.agents["project-planner-agent"]],
            count=1,
            shutdown=shutdown,
            repo_root=temp_git_repo,
        )
    )
    await asyncio.sleep(0.15)
    shutdown.force_shutdown()
    await asyncio.wait_for(task, timeout=3)
    assert seen == []
    assert not sched_expired.path.exists()


@pytest.mark.asyncio
async def test_resume_unfinished_false_skips_resume_and_keeps_leftover(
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
        schedule_poll=0.05,
        preserve_unfinished_work=True,
    )
    config = load_config(cfg_dir)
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
    code = await run_supervisor(
        config,
        [config.agents["project-planner-agent"]],
        count=1,
        repo_root=temp_git_repo,
        resume_unfinished=False,
    )
    assert code == 0
    assert leftover.path.exists()
    assert seen and seen[0] != leftover.path

    # Scheduled slot with resume_unfinished=False does not wake at start.
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=["project-planner-agent"],
        cooldown=0,
        stagger=0,
        schedule_poll=0.05,
        preserve_unfinished_work=True,
        schedules={"later": {"cron": "0 0 2 1 *", "agents": ["project-planner-agent"]}},
    )
    sched_config = load_config(cfg_dir)
    sched_leftover = create_worktree(temp_git_repo, wt_dir, "later-project-planner-agent-1")
    (sched_leftover.path / "KEEP.txt").write_text("keep\n", encoding="utf-8")
    write_resume_issue(sched_leftover, "none")
    monkeypatch.setattr(
        sup,
        "schedule_now",
        lambda *_a, **_k: datetime(2027, 1, 1, 10, 0, tzinfo=UTC),
    )
    seen.clear()
    shutdown = ShutdownController()
    task = asyncio.create_task(
        run_supervisor(
            sched_config,
            [sched_config.agents["project-planner-agent"]],
            count=1,
            shutdown=shutdown,
            repo_root=temp_git_repo,
            resume_unfinished=False,
        )
    )
    await asyncio.sleep(0.15)
    shutdown.force_shutdown()
    await asyncio.wait_for(task, timeout=3)
    assert seen == []
    assert sched_leftover.path.exists()


@pytest.mark.asyncio
async def test_exit_zero_with_dirty_files_deletes_by_default_and_preserves_when_opted_in(
    temp_git_repo: Path, fake_cli: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_orc import supervisor as sup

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
    seen: list[Path] = []

    def dirty_exit_zero(_running, _cfg, *, workdir: Path, **_kwargs) -> int:
        seen.append(workdir)
        (workdir / "stray.uid").write_text("uid://stray\n", encoding="utf-8")
        return 0

    monkeypatch.setattr(sup, "run_skill_once", dirty_exit_zero)
    code = await run_supervisor(
        config,
        [config.agents["project-planner-agent"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert len(seen) == 1
    assert not seen[0].exists()

    # Opt-in preserve_on_exit_zero=True keeps the dirty worktree on exit 0.
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=["project-planner-agent"],
        cooldown=0,
        stagger=0,
        preserve_unfinished_work=True,
        preserve_on_exit_zero=True,
    )
    config_opt_in = load_config(cfg_dir)
    seen.clear()
    code = await run_supervisor(
        config_opt_in,
        [config_opt_in.agents["project-planner-agent"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert len(seen) == 1
    kept = seen[0]
    assert kept.exists()

    # Resumed exit 0 with no changes deletes the worktree.
    monkeypatch.setattr(sup, "run_skill_once", lambda *_a, **_k: 0)
    code = await run_supervisor(
        config_opt_in,
        [config_opt_in.agents["project-planner-agent"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert not kept.exists()


@pytest.mark.asyncio
async def test_failed_run_with_only_ignored_files_deletes_worktree(
    temp_git_repo: Path, fake_cli: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_orc import supervisor as sup

    cfg_dir = temp_git_repo / ".orc"
    write_test_config(
        cfg_dir,
        fake_cli=fake_cli,
        agents=["project-planner-agent"],
        cooldown=0,
        stagger=0,
        preserve_unfinished_work=True,
        preserve_ignore_patterns=["*.uid"],
    )
    config = load_config(cfg_dir)
    seen: list[Path] = []

    def fail_uid_only(_running, _cfg, *, workdir: Path, **_kwargs) -> int:
        seen.append(workdir)
        (workdir / "generated.uid").write_text("uid://gen\n", encoding="utf-8")
        return 1

    monkeypatch.setattr(sup, "run_skill_once", fail_uid_only)
    code = await run_supervisor(
        config,
        [config.agents["project-planner-agent"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert seen and not seen[0].exists()

    def fail_mixed(_running, _cfg, *, workdir: Path, **_kwargs) -> int:
        seen.append(workdir)
        (workdir / "generated.uid").write_text("uid://gen\n", encoding="utf-8")
        (workdir / "WIP.txt").write_text("real work\n", encoding="utf-8")
        return 1

    monkeypatch.setattr(sup, "run_skill_once", fail_mixed)
    code = await run_supervisor(
        config,
        [config.agents["project-planner-agent"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert len(seen) == 2 and seen[1].exists()


@pytest.mark.asyncio
async def test_cmd_no_progress_bailout_ignores_uid_churn(
    temp_git_repo: Path, fake_cli: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_orc import supervisor as sup
    from agent_orc.providers.cmd import EXIT_MAX_TURNS_REACHED

    cfg_dir = temp_git_repo / ".orc"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "config.yaml").write_text(
        yaml.dump(
            {
                "orchestrator": {
                    "cooldown_seconds": 0,
                    "stagger_seconds": 0,
                    "worktrees_dir": ".orc/worktrees",
                    "logs_dir": ".orc/logs",
                    "pull_before_run": False,
                    "preserve_unfinished_work": True,
                    "preserve_ignore_patterns": ["*.uid"],
                    "max_continuations": 5,
                    "max_no_progress_continuations": 2,
                },
                "providers": {"cmd": {"command": ["cmd", "-p", "{prompt}"]}},
                "agents": {
                    "worker": {
                        "skill": "worker",
                        "provider": "cmd",
                        "enabled": True,
                        "prompt": "do work",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    config = load_config(cfg_dir)
    calls = 0

    def churn_uid(_running, _cfg, *, workdir: Path, **_kwargs) -> int:
        nonlocal calls
        calls += 1
        (workdir / f"churn-{calls}.uid").write_text(f"uid://{calls}\n", encoding="utf-8")
        return EXIT_MAX_TURNS_REACHED

    monkeypatch.setattr(sup, "run_skill_once", churn_uid)
    code = await run_supervisor(
        config,
        [config.agents["worker"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert calls == 2


@pytest.mark.asyncio
async def test_resumed_exit_zero_touching_only_ignored_uid_deletes_worktree(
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
        preserve_on_exit_zero=True,
        preserve_ignore_patterns=["*.uid"],
    )
    config = load_config(cfg_dir)
    wt_dir = temp_git_repo / ".orc" / "worktrees"
    session = create_worktree(temp_git_repo, wt_dir, "project-planner-agent-1")
    (session.path / "WIP.txt").write_text("existing\n", encoding="utf-8")
    write_resume_issue(session, "none")

    def touch_uid_only(_running, _cfg, *, workdir: Path, **_kwargs) -> int:
        (workdir / "recreated.uid").write_text("uid://new\n", encoding="utf-8")
        return 0

    monkeypatch.setattr(sup, "run_skill_once", touch_uid_only)
    code = await run_supervisor(
        config,
        [config.agents["project-planner-agent"]],
        count=1,
        repo_root=temp_git_repo,
    )
    assert code == 0
    assert not session.path.exists()
