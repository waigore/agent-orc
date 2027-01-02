from __future__ import annotations

from pathlib import Path

import yaml


def write_test_config(
    config_dir: Path,
    *,
    fake_cli: Path,
    agents: list[str] | None = None,
    cooldown: float = 0,
    stagger: float = 0,
    gate_initial: float | None = None,
    gate_max: float = 60,
    schedule_poll: float = 5,
    pull_before_run: bool = False,
    gates: dict[str, list[str]] | None = None,
    agent_timing: dict[str, dict] | None = None,
    schedules: dict[str, dict] | None = None,
    preserve_unfinished_work: bool = False,
    preserve_on_exit_zero: bool | None = None,
    preserve_ignore_patterns: list[str] | None = None,
    resume_max_age_seconds: float | None = None,
) -> Path:
    config_dir.mkdir(parents=True, exist_ok=True)
    names = agents or [
        "project-planner-agent",
        "issue-workflow-review-agent",
    ]
    agent_map = {}
    for name in names:
        entry: dict = {
            "skill": name,
            "provider": "fake",
            "enabled": True,
            "prompt": f"run {name}",
        }
        if gates and name in gates:
            entry["gate"] = {"command": gates[name]}
        if agent_timing and name in agent_timing:
            entry.update(agent_timing[name])
        agent_map[name] = entry

    orchestrator = {
        "cooldown_seconds": cooldown,
        "gate_backoff_max_seconds": gate_max,
        "stagger_seconds": stagger,
        "schedule_poll_seconds": schedule_poll,
        "worktrees_dir": ".orc/worktrees",
        "logs_dir": ".orc/logs",
        "repo_root": ".",
        "pull_before_run": pull_before_run,
        "default_branch": "main",
        "preserve_unfinished_work": preserve_unfinished_work,
    }
    if gate_initial is not None:
        orchestrator["gate_backoff_initial_seconds"] = gate_initial
    if preserve_on_exit_zero is not None:
        orchestrator["preserve_on_exit_zero"] = preserve_on_exit_zero
    if preserve_ignore_patterns is not None:
        orchestrator["preserve_ignore_patterns"] = preserve_ignore_patterns
    if resume_max_age_seconds is not None:
        orchestrator["resume_max_age_seconds"] = resume_max_age_seconds

    data: dict = {
        "orchestrator": orchestrator,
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
    if schedules:
        data["schedules"] = schedules
    path = config_dir / "config.yaml"
    path.write_text(yaml.dump(data), encoding="utf-8")
    return path
