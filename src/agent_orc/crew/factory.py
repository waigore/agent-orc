"""Build a light CrewAI Agent/Task/Crew and execute the provider CLI tool."""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from crewai import Agent, Crew, Process, Task

from agent_orc.assignment import UNASSIGNED_ISSUE
from agent_orc.config import AgentConfig, AppConfig
from agent_orc.crew.tools import ProviderCliTool, run_provider_command
from agent_orc.logging_setup import agent_run_log_path
from agent_orc.messaging import publish
from agent_orc.providers import render_command
from agent_orc.providers.cmd import ensure_max_turns
from agent_orc.providers.grok import ensure_output_format_json, is_grok_command
from agent_orc.providers.hermes import (
    ensure_usage_file,
    is_hermes_command,
    trust_project_skills,
)
from agent_orc.providers.opencode import (
    bind_session,
    delete_session,
    export_session,
    is_opencode_command,
)
from agent_orc.usage import (
    RunUsage,
    parse_grok_stdout,
    parse_hermes_usage_file,
    parse_opencode_export,
    record_complete_usage,
)

logger = logging.getLogger("agent_orc.crew")


def build_crew(
    agent_cfg: AgentConfig,
    config: AppConfig,
    *,
    workdir: Path,
    log_path: Path,
) -> tuple[Crew, ProviderCliTool, str | None]:
    template = config.providers[agent_cfg.provider]
    command = render_command(
        template,
        prompt=agent_cfg.prompt,
        workdir=str(workdir),
        skill=agent_cfg.skill,
    )
    command, session_id = bind_session(command)
    command = ensure_max_turns(command)
    tool = ProviderCliTool(
        command=command,
        workdir=str(workdir),
        log_path=str(log_path),
    )
    agent = Agent(
        role=f"{agent_cfg.name} runner",
        goal=f"Execute the {agent_cfg.skill} skill once via the CLI tool",
        backstory="Orchestrated unattended skill runner for agent-orc.",
        tools=[tool],
        verbose=False,
        allow_delegation=False,
    )
    task = Task(
        description=(
            f"Call the run_agent_cli tool exactly once, then finish. Skill: {agent_cfg.skill}."
        ),
        expected_output="CLI exit success",
        agent=agent,
        tools=[tool],
    )
    crew = Crew(
        agents=[agent],
        tasks=[task],
        process=Process.sequential,
        verbose=False,
    )
    return crew, tool, session_id


def _prepare_usage_capture(
    command: list[str],
    *,
    log_path: Path,
) -> tuple[list[str], Path | None]:
    """Inject provider flags for usage capture. Returns (command, hermes_usage_path)."""
    if is_hermes_command(command):
        hermes_path = Path(str(log_path) + ".hermes-usage.json")
        return ensure_usage_file(command, hermes_path), hermes_path
    if is_grok_command(command):
        return ensure_output_format_json(command), None
    return list(command), None


def _extract_usage(
    command: list[str],
    *,
    log_path: Path,
    workdir: Path,
    session_id: str | None,
    hermes_usage_path: Path | None,
) -> RunUsage | None:
    if is_opencode_command(command) and session_id is not None:
        binary = command[0] if command else "opencode"
        data = export_session(session_id, cwd=workdir, binary=binary)
        if data is None:
            return None
        return parse_opencode_export(data)
    if is_hermes_command(command) and hermes_usage_path is not None:
        return parse_hermes_usage_file(hermes_usage_path)
    if is_grok_command(command):
        try:
            text = log_path.read_text(encoding="utf-8")
        except OSError:
            return None
        return parse_grok_stdout(text)
    return None


def run_skill_once(
    agent_cfg: AgentConfig,
    config: AppConfig,
    *,
    workdir: Path,
    logs_dir: Path,
    repo_root: Path | None = None,
    on_pid: Callable[[int], None] | None = None,
    on_pid_done: Callable[[int], None] | None = None,
    on_opencode_session: Callable[[str], None] | None = None,
    on_opencode_session_done: Callable[[str], None] | None = None,
    use_crew_kickoff: bool = False,
    parallel_id: int = 1,
    issue: str = UNASSIGNED_ISSUE,
    log_path: Path | None = None,
    append_log: bool = False,
) -> int:
    """
    Construct CrewAI objects, then run the provider CLI.

    By default invokes the tool directly (no LLM required). Set
    use_crew_kickoff=True to call crew.kickoff() instead.

    For OpenCode providers, binds a session id via `--session` and deletes it
    with `opencode session delete` when the run ends (so a restarted server
    will not respawn a killed session).

    For Hermes providers, runs `hermes skills trust` on the worktree and
    repo root before the CLI so project skills load; trust failures are
    logged and ignored.

    On a complete exit (code 0) with usable provider usage, appends one row to
    ``{logs_dir}/usage.jsonl``. Interrupted / incomplete sessions are skipped.
    """
    if log_path is None:
        log_path = agent_run_log_path(logs_dir, agent_cfg.name, parallel_id)
        append_log = False
    else:
        log_path = Path(log_path)
        log_path.parent.mkdir(parents=True, exist_ok=True)
    if not append_log:
        log_path.write_text("", encoding="utf-8")
    crew, tool, session_id = build_crew(agent_cfg, config, workdir=workdir, log_path=log_path)
    prepared, hermes_usage_path = _prepare_usage_capture(tool.command, log_path=log_path)
    tool.command = prepared
    publish(
        "skill.start",
        {
            "agent": agent_cfg.name,
            "parallel_id": parallel_id,
            "issue": issue,
            "workdir": str(workdir),
            "opencode_session": session_id,
        },
    )
    tool.set_pid_hooks(on_pid, on_pid_done)
    if session_id is not None and on_opencode_session is not None:
        on_opencode_session(session_id)

    if is_hermes_command(tool.command):
        binary = tool.command[0] if tool.command else "hermes"
        trust_project_skills(workdir, repo_root, binary=binary)

    code = 1
    usage_row: dict[str, Any] | None = None
    try:
        if use_crew_kickoff:
            try:
                crew.kickoff()
                code = tool.last_returncode
            except Exception:
                logger.exception("crew.kickoff failed for %s", agent_cfg.name)
                code = tool.last_returncode or 1
        else:
            code = run_provider_command(
                tool.command,
                workdir=workdir,
                log_path=log_path,
                on_pid=on_pid,
                on_pid_done=on_pid_done,
            )
    finally:
        if code == 0:
            try:
                usage = _extract_usage(
                    tool.command,
                    log_path=log_path,
                    workdir=workdir,
                    session_id=session_id,
                    hermes_usage_path=hermes_usage_path,
                )
                usage_row = record_complete_usage(
                    logs_dir,
                    usage,
                    agent=agent_cfg.name,
                    parallel_id=parallel_id,
                    issue=issue,
                    log=str(log_path),
                    provider_name=agent_cfg.provider,
                )
            except Exception:
                logger.exception("usage capture failed for %s", agent_cfg.name)
        if session_id is not None:
            binary = tool.command[0] if tool.command else "opencode"
            delete_session(session_id, cwd=workdir, binary=binary)
            if on_opencode_session_done is not None:
                on_opencode_session_done(session_id)

    end_payload: dict[str, Any] = {
        "agent": agent_cfg.name,
        "parallel_id": parallel_id,
        "issue": issue,
        "exit_code": code,
        "log": str(log_path),
        "opencode_session": session_id,
        "usage": usage_row,
    }
    publish("skill.end", end_payload)
    return code
