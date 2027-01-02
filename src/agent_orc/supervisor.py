"""Parallel per-slot loops with gates, issue claims, worktrees, cooldowns, and cron schedules."""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

from agent_orc import messaging
from agent_orc.api import ApiContext, start_control_server
from agent_orc.assignment import (
    UNASSIGNED_ISSUE,
    IssueListError,
    IssueOwnership,
    list_issue_candidates,
    render_agent_prompt,
)
from agent_orc.client import check_health
from agent_orc.config import (
    AgentConfig,
    AppConfig,
    ScheduleConfig,
    is_composite,
    resolved_cooldown_seconds,
    resolved_gate_backoff_initial_seconds,
    resolved_gate_backoff_max_seconds,
    resolved_max_continuations,
    resolved_max_no_progress_continuations,
    resolved_preserve_ignore_patterns,
    resolved_preserve_on_exit_zero,
    resolved_preserve_unfinished_work,
    resolved_resume_max_age_seconds,
)
from agent_orc.crew.factory import run_skill_once
from agent_orc.gate import gate_passes, next_gate_backoff
from agent_orc.housekeeping import run_housekeeping
from agent_orc.providers.agy import is_agy_command
from agent_orc.providers.cmd import (
    EXIT_MAX_TURNS_REACHED,
    build_continuation_prompt,
    is_cmd_command,
)
from agent_orc.schedule import cron_matches, minute_floor, schedule_now, scheduled_agent_names
from agent_orc.shutdown import OpenCodeSessionRef, ShutdownController
from agent_orc.state import (
    DaemonState,
    RunRecord,
    SlotState,
    daemon_discovery_path,
    find_usage_for_log,
    iso_utc,
    make_run_identity,
    pid_is_alive,
    read_discovery,
    remove_discovery_if_owned,
    utc_now,
    write_discovery_file,
)
from agent_orc.worktree import (
    WorktreeSession,
    create_worktree,
    delete_worktree,
    find_resumable_worktree,
    pull_repo,
    read_resume_issue,
    touch_resume_meta,
    worktree_fingerprint,
    worktree_has_unfinished_work,
    write_resume_issue,
)

logger = logging.getLogger("agent_orc.supervisor")


def build_resume_prompt(original_prompt: str) -> str:
    """Wrap the original prompt when a slot resumes an unfinished worktree."""
    return (
        "Continuation: the previous run stopped before finishing. "
        "You are in the same git worktree with unfinished work. "
        "First inspect `git status`, `git diff`, and `git log -n 5` to see what work is "
        "already in progress, then continue and finish the task without redoing completed work. "
        "If the issue or task is already resolved, report that and exit without modifying "
        "the worktree.\n\n"
        f"{original_prompt}"
    )


def chain_step_worktree_key(
    agent_name: str, parallel_id: int, step_index: int, step_name: str
) -> str:
    safe_step = step_name.replace(":", "-").replace("/", "-")
    return f"{agent_name}-{parallel_id}-s{step_index + 1}-{safe_step}"


def _wake_iso(seconds: float) -> str:
    return iso_utc(utc_now() + timedelta(seconds=max(0.0, seconds)))


def _set_slot(
    state: DaemonState,
    slot: SlotState | None,
    new_state: str | None = None,
    **fields: object,
) -> None:
    if slot is None:
        return
    if new_state is not None:
        slot.state = new_state
    for key, value in fields.items():
        setattr(slot, key, value)
    state.update_slot(slot)


async def _maybe_write_discovery(
    config: AppConfig,
    ctx: ApiContext,
    *,
    count: int | None,
) -> Path | None:
    path = daemon_discovery_path(config.config_dir)
    if count is not None:
        existing = read_discovery(path)
        if existing is not None:
            owner_pid = existing.get("pid")
            host = existing.get("host")
            port = existing.get("port")
            token = existing.get("token")
            if (
                isinstance(owner_pid, int)
                and owner_pid != os.getpid()
                and pid_is_alive(owner_pid)
                and isinstance(host, str)
                and isinstance(port, int)
                and isinstance(token, str)
            ):
                healthy = await asyncio.to_thread(check_health, host, port, token, timeout=1.0)
                if healthy:
                    logger.warning(
                        "another daemon (pid %s) owns %s; finite run will not overwrite it",
                        owner_pid,
                        path,
                    )
                    return None
    return write_discovery_file(
        config.config_dir,
        host=ctx.host,
        port=ctx.port,
        token=ctx.token,
        repo_root=ctx.repo_root,
        logs_dir=ctx.logs_dir,
        version=ctx.version,
        started_at=ctx.started_at,
    )


async def _run_housekeeping_once(
    state: DaemonState,
    logs_dir: Path,
    retention_days: int,
) -> None:
    report = await asyncio.to_thread(
        run_housekeeping,
        logs_dir,
        retention_days=retention_days,
        active_log_paths=state.active_log_paths(),
        active_run_ids=set(state.active_runs),
    )
    state.last_housekeeping = report.ran_at
    messaging.publish("housekeeping.done", report.to_dict())


async def _sleep_with_shutdown(seconds: float, shutdown: ShutdownController) -> None:
    if seconds <= 0:
        return
    loop = asyncio.get_event_loop()
    end = loop.time() + seconds
    while loop.time() < end:
        if shutdown.shutting_down:
            return
        await asyncio.sleep(min(0.5, end - loop.time()))


async def _housekeeping_loop(
    state: DaemonState,
    logs_dir: Path,
    retention_days: int,
    interval_seconds: float,
    shutdown: ShutdownController,
) -> None:
    while True:
        await _sleep_with_shutdown(interval_seconds, shutdown)
        if shutdown.shutting_down:
            return
        try:
            await _run_housekeeping_once(state, logs_dir, retention_days)
        except Exception:
            logger.exception("periodic housekeeping failed")


async def _find_slot_resumable(
    config: AppConfig,
    agent: AgentConfig,
    *,
    worktrees_dir: Path,
    worktree_key: str,
    repo_root: Path,
    resume_unfinished: bool,
) -> WorktreeSession | None:
    if not resume_unfinished or not resolved_preserve_unfinished_work(agent, config.orchestrator):
        return None
    max_age = resolved_resume_max_age_seconds(agent, config.orchestrator)
    ignore_patterns = resolved_preserve_ignore_patterns(agent, config.orchestrator)
    return await asyncio.to_thread(
        find_resumable_worktree,
        worktrees_dir,
        worktree_key,
        repo_root,
        max_age_seconds=max_age,
        ignore_patterns=ignore_patterns,
    )


async def _claim_issues(
    *,
    label: str,
    owner: str,
    ownership: IssueOwnership,
    command: list[str],
    repo_root: Path,
    config: AppConfig,
    agent: AgentConfig,
    worktrees_dir: Path,
    worktree_key: str,
    resume_unfinished: bool,
) -> tuple[str, int] | None:
    try:
        candidates = await asyncio.to_thread(
            list_issue_candidates, command, cwd=repo_root, owner=owner
        )
    except IssueListError as exc:
        logger.info("%s issue list failed: %s", label, exc)
        return None
    while (
        leftover := await _find_slot_resumable(
            config,
            agent,
            worktrees_dir=worktrees_dir,
            worktree_key=worktree_key,
            repo_root=repo_root,
            resume_unfinished=resume_unfinished,
        )
    ) is not None:
        resume_issue = read_resume_issue(leftover)
        if resume_issue is None or not resume_issue.isdigit():
            break
        number = int(resume_issue)
        if number in candidates.numbers:
            if await ownership.claim_number(owner, number, candidates.roles):
                logger.info("%s resuming unfinished work for issue %s", label, number)
                return str(number), number
            return None
        logger.info(
            "%s discarding stale worktree %s (issue %s no longer eligible)",
            label,
            leftover.path,
            number,
        )
        await asyncio.to_thread(delete_worktree, leftover)
    claimed = await ownership.claim(owner, candidates.numbers, candidates.roles)
    if claimed is None:
        return None
    return str(claimed), claimed


async def _step_has_valid_resumable(
    config: AppConfig,
    step: AgentConfig,
    *,
    owner: str,
    worktrees_dir: Path,
    worktree_key: str,
    repo_root: Path,
    resume_unfinished: bool,
    check_issues: bool,
) -> bool:
    leftover = await _find_slot_resumable(
        config,
        step,
        worktrees_dir=worktrees_dir,
        worktree_key=worktree_key,
        repo_root=repo_root,
        resume_unfinished=resume_unfinished,
    )
    if leftover is None:
        return False
    if check_issues and step.issues is not None:
        resume_issue = read_resume_issue(leftover)
        if resume_issue is not None and resume_issue.isdigit():
            try:
                candidates = await asyncio.to_thread(
                    list_issue_candidates, step.issues.command, cwd=repo_root, owner=owner
                )
            except IssueListError as exc:
                logger.info("%s issue list failed while checking resume: %s", owner, exc)
                return False
            while leftover is not None:
                ri = read_resume_issue(leftover)
                if ri is None or not ri.isdigit() or int(ri) in candidates.numbers:
                    break
                logger.info(
                    "%s discarding stale worktree %s (issue %s no longer eligible)",
                    owner,
                    leftover.path,
                    ri,
                )
                await asyncio.to_thread(delete_worktree, leftover)
                leftover = await _find_slot_resumable(
                    config,
                    step,
                    worktrees_dir=worktrees_dir,
                    worktree_key=worktree_key,
                    repo_root=repo_root,
                    resume_unfinished=resume_unfinished,
                )
            return leftover is not None
    return True


async def _schedule_should_resume_now(
    config: AppConfig,
    schedule: ScheduleConfig,
    agent: AgentConfig,
    *,
    parallel_id: int,
    worktrees_dir: Path,
    repo_root: Path,
    resume_unfinished: bool,
) -> bool:
    if not resume_unfinished:
        return False
    if is_composite(agent):
        for step_index, step in enumerate(agent.chain or []):
            has_valid = await _step_has_valid_resumable(
                config,
                step,
                owner=f"{step.name}#{parallel_id}",
                worktrees_dir=worktrees_dir,
                worktree_key=chain_step_worktree_key(
                    agent.name, parallel_id, step_index, step.name
                ),
                repo_root=repo_root,
                resume_unfinished=resume_unfinished,
                check_issues=True,
            )
            if has_valid:
                return True
        return False
    return await _step_has_valid_resumable(
        config,
        agent,
        owner=f"{agent.name}#{parallel_id}",
        worktrees_dir=worktrees_dir,
        worktree_key=f"{schedule.name}-{agent.name}-{parallel_id}",
        repo_root=repo_root,
        resume_unfinished=resume_unfinished,
        check_issues=agent.parallel_run > 1,
    )


async def run_supervisor(
    config: AppConfig,
    agents: list[AgentConfig],
    *,
    count: int | None = None,
    shutdown: ShutdownController | None = None,
    repo_root: Path | None = None,
    resume_unfinished: bool = True,
) -> int:
    """
    Run one loop per parallel slot. Slots of every agent share one issue map.

    Agents named under any ``schedules:`` entry are schedule-only: they fire once
    per due cron tick (skip missed ticks while a run is in progress) instead of
    looping on cooldown.

    count=None means daemon (forever). count=N means each recurring slot runs N
    times and each schedule slot completes N successful fires (gate misses and
    claim misses do not count). For composites, one run / fire is one full chain
    pass.
    """
    ctl = shutdown or ShutdownController()
    root = (repo_root or Path(config.orchestrator.repo_root)).resolve()
    worktrees_dir = (root / config.orchestrator.worktrees_dir).resolve()
    logs_dir = (root / config.orchestrator.logs_dir).resolve()
    logs_dir.mkdir(parents=True, exist_ok=True)
    worktrees_dir.mkdir(parents=True, exist_ok=True)
    ownership = IssueOwnership()
    state = DaemonState()

    scheduled_names = scheduled_agent_names(config)
    selected_by_name = {a.name: a for a in agents}
    recurring = [a for a in agents if a.name not in scheduled_names]
    recurring_slots = _expand_slots(recurring)

    schedule_meta: list[tuple[ScheduleConfig, AgentConfig, int]] = []
    for schedule in config.schedules.values():
        for agent_name in schedule.agents:
            agent = selected_by_name.get(agent_name)
            if agent is None:
                continue
            for parallel_id in range(1, agent.parallel_run + 1):
                schedule_meta.append((schedule, agent, parallel_id))

    server_handle = None
    discovery_path: Path | None = None
    housekeeping_task: asyncio.Task[None] | None = None
    tasks: list[asyncio.Task[int]] = []

    try:
        if config.orchestrator.control_enabled:
            ctx = ApiContext(
                state=state,
                config=config,
                token=secrets.token_urlsafe(32),
                repo_root=root,
                logs_dir=logs_dir,
                worktrees_dir=worktrees_dir,
                host=config.orchestrator.control_host,
                port=config.orchestrator.control_port,
            )
            server_handle = await start_control_server(ctx)
            discovery_path = await _maybe_write_discovery(config, ctx, count=count)

        retention_days = config.orchestrator.log_retention_days
        await _run_housekeeping_once(state, logs_dir, retention_days)
        interval = config.orchestrator.housekeeping_interval_seconds
        if interval > 0:
            housekeeping_task = asyncio.create_task(
                _housekeeping_loop(state, logs_dir, retention_days, interval, ctl),
                name="housekeeping",
            )

        for index, (agent, parallel_id) in enumerate(recurring_slots):
            kind = "composite" if is_composite(agent) else "leaf"
            slot = SlotState(
                slot_id=f"{agent.name}#{parallel_id}",
                agent=agent.name,
                parallel_id=parallel_id,
                kind=kind,
                schedule=None,
                state="starting",
            )
            state.register_slot(slot)
            tasks.append(
                asyncio.create_task(
                    _skill_loop(
                        config,
                        agent,
                        parallel_id=parallel_id,
                        index=index,
                        count=count,
                        shutdown=ctl,
                        repo_root=root,
                        worktrees_dir=worktrees_dir,
                        logs_dir=logs_dir,
                        ownership=ownership,
                        resume_unfinished=resume_unfinished,
                        state=state,
                        slot=slot,
                    ),
                    name=f"skill:{agent.name}#{parallel_id}",
                )
            )

        base_index = len(recurring_slots)
        for offset, (schedule, agent, parallel_id) in enumerate(schedule_meta):
            slot = SlotState(
                slot_id=f"{schedule.name}:{agent.name}#{parallel_id}",
                agent=agent.name,
                parallel_id=parallel_id,
                kind="schedule",
                schedule=schedule.name,
                state="starting",
            )
            state.register_slot(slot)
            tasks.append(
                asyncio.create_task(
                    _schedule_loop(
                        config,
                        schedule,
                        agent,
                        parallel_id=parallel_id,
                        index=base_index + offset,
                        count=count,
                        shutdown=ctl,
                        repo_root=root,
                        worktrees_dir=worktrees_dir,
                        logs_dir=logs_dir,
                        ownership=ownership,
                        resume_unfinished=resume_unfinished,
                        state=state,
                        slot=slot,
                    ),
                    name=f"schedule:{schedule.name}:{agent.name}#{parallel_id}",
                )
            )

        if not tasks:
            logger.error("no agent slots to run")
            return 1

        results = await asyncio.gather(*tasks, return_exceptions=True)
        exit_code = 0
        labels = [t.get_name() for t in tasks]
        for label, result in zip(labels, results, strict=True):
            if isinstance(result, Exception):
                logger.error("%s failed: %s", label, result)
                exit_code = 1
            elif isinstance(result, int) and result != 0:
                exit_code = result
        return exit_code
    finally:
        for slot in list(state.slots.values()):
            if slot.state != "stopped":
                _set_slot(state, slot, "stopped", current_run_id=None, next_wake_at=None)
        if housekeeping_task is not None:
            housekeeping_task.cancel()
            try:
                await housekeeping_task
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.exception("housekeeping task failed")
        if server_handle is not None:
            await server_handle.stop()
        if discovery_path is not None:
            remove_discovery_if_owned(discovery_path)


def _expand_slots(agents: list[AgentConfig]) -> list[tuple[AgentConfig, int]]:
    slots: list[tuple[AgentConfig, int]] = []
    for agent in agents:
        for parallel_id in range(1, agent.parallel_run + 1):
            slots.append((agent, parallel_id))
    return slots


async def _skill_loop(
    config: AppConfig,
    agent: AgentConfig,
    *,
    parallel_id: int,
    index: int,
    count: int | None,
    shutdown: ShutdownController,
    repo_root: Path,
    worktrees_dir: Path,
    logs_dir: Path,
    ownership: IssueOwnership,
    resume_unfinished: bool = True,
    state: DaemonState,
    slot: SlotState,
) -> int:
    orch = config.orchestrator
    if index > 0 and orch.stagger_seconds > 0:
        await asyncio.sleep(orch.stagger_seconds * index)

    if is_composite(agent):
        return await _chain_loop(
            config,
            agent,
            parallel_id=parallel_id,
            count=count,
            shutdown=shutdown,
            repo_root=repo_root,
            worktrees_dir=worktrees_dir,
            logs_dir=logs_dir,
            ownership=ownership,
            resume_unfinished=resume_unfinished,
            state=state,
            slot=slot,
        )

    runs_done = 0
    consecutive_misses = 0
    owner = f"{agent.name}#{parallel_id}"
    logger.info("skill loop started: %s slot %s (count=%s)", agent.name, parallel_id, count)

    async def miss(reason: str) -> None:
        nonlocal consecutive_misses
        consecutive_misses += 1
        delay = next_gate_backoff(
            0.0,
            initial=resolved_gate_backoff_initial_seconds(agent, orch),
            maximum=resolved_gate_backoff_max_seconds(agent, orch),
            consecutive_misses=consecutive_misses,
        )
        logger.info(
            "%s slot %s %s #%s; sleeping %.1fs",
            agent.name,
            parallel_id,
            reason,
            consecutive_misses,
            delay,
        )
        _set_slot(
            state,
            slot,
            "backoff",
            consecutive_misses=consecutive_misses,
            next_wake_at=_wake_iso(delay),
        )
        await _sleep_interruptible(delay, shutdown)
        _set_slot(state, slot, next_wake_at=None)

    while True:
        if shutdown.shutting_down:
            return 0
        if count is not None and runs_done >= count:
            logger.info(
                "skill loop finished: %s slot %s (%s runs)",
                agent.name,
                parallel_id,
                runs_done,
            )
            return 0

        _set_slot(state, slot, "gating", consecutive_misses=consecutive_misses, next_wake_at=None)
        fired = await _leaf_attempt(
            config,
            agent,
            parallel_id=parallel_id,
            owner=owner,
            ownership=ownership,
            shutdown=shutdown,
            repo_root=repo_root,
            worktrees_dir=worktrees_dir,
            logs_dir=logs_dir,
            worktree_key=f"{agent.name}-{parallel_id}",
            resume_unfinished=resume_unfinished,
            state=state,
            slot=slot,
        )
        if not fired:
            await miss("gate or claim miss")
            continue

        consecutive_misses = 0
        runs_done += 1
        _set_slot(
            state,
            slot,
            "idle",
            runs_completed=runs_done,
            consecutive_misses=0,
            next_wake_at=None,
        )
        if count is not None and runs_done >= count:
            logger.info(
                "skill loop finished: %s slot %s (%s runs)",
                agent.name,
                parallel_id,
                runs_done,
            )
            return 0

        cooldown = resolved_cooldown_seconds(agent, orch)
        if cooldown > 0:
            _set_slot(state, slot, "cooldown", next_wake_at=_wake_iso(cooldown))
            await _sleep_interruptible(cooldown, shutdown)
            _set_slot(state, slot, next_wake_at=None)


async def _chain_loop(
    config: AppConfig,
    agent: AgentConfig,
    *,
    parallel_id: int,
    count: int | None,
    shutdown: ShutdownController,
    repo_root: Path,
    worktrees_dir: Path,
    logs_dir: Path,
    ownership: IssueOwnership,
    resume_unfinished: bool = True,
    state: DaemonState,
    slot: SlotState,
) -> int:
    orch = config.orchestrator
    runs_done = 0
    consecutive_misses = 0
    logger.info(
        "chain loop started: %s slot %s (%s steps, count=%s)",
        agent.name,
        parallel_id,
        len(agent.chain or []),
        count,
    )

    async def miss(reason: str) -> None:
        nonlocal consecutive_misses
        consecutive_misses += 1
        delay = next_gate_backoff(
            0.0,
            initial=resolved_gate_backoff_initial_seconds(agent, orch),
            maximum=resolved_gate_backoff_max_seconds(agent, orch),
            consecutive_misses=consecutive_misses,
        )
        logger.info(
            "%s slot %s %s #%s; sleeping %.1fs",
            agent.name,
            parallel_id,
            reason,
            consecutive_misses,
            delay,
        )
        _set_slot(
            state,
            slot,
            "backoff",
            consecutive_misses=consecutive_misses,
            current_step=None,
            next_wake_at=_wake_iso(delay),
        )
        await _sleep_interruptible(delay, shutdown)
        _set_slot(state, slot, next_wake_at=None)

    while True:
        if shutdown.shutting_down:
            return 0
        if count is not None and runs_done >= count:
            logger.info(
                "chain loop finished: %s slot %s (%s passes)",
                agent.name,
                parallel_id,
                runs_done,
            )
            return 0

        _set_slot(state, slot, "gating", consecutive_misses=consecutive_misses, next_wake_at=None)
        fired = await _chain_attempt(
            config,
            agent,
            parallel_id=parallel_id,
            ownership=ownership,
            shutdown=shutdown,
            repo_root=repo_root,
            worktrees_dir=worktrees_dir,
            logs_dir=logs_dir,
            resume_unfinished=resume_unfinished,
            state=state,
            slot=slot,
        )
        if not fired:
            await miss("gate miss")
            continue

        consecutive_misses = 0
        _set_slot(state, slot, "idle", current_step=None, consecutive_misses=0)
        cooldown = resolved_cooldown_seconds(agent, orch)
        if cooldown > 0:
            _set_slot(state, slot, "cooldown", next_wake_at=_wake_iso(cooldown))
            await _sleep_interruptible(cooldown, shutdown)
            _set_slot(state, slot, next_wake_at=None)

        runs_done += 1
        _set_slot(state, slot, "idle", runs_completed=runs_done, consecutive_misses=0)
        if count is not None and runs_done >= count:
            logger.info(
                "chain loop finished: %s slot %s (%s passes)",
                agent.name,
                parallel_id,
                runs_done,
            )
            return 0


async def _schedule_loop(
    config: AppConfig,
    schedule: ScheduleConfig,
    agent: AgentConfig,
    *,
    parallel_id: int,
    index: int,
    count: int | None,
    shutdown: ShutdownController,
    repo_root: Path,
    worktrees_dir: Path,
    logs_dir: Path,
    ownership: IssueOwnership,
    resume_unfinished: bool = True,
    state: DaemonState,
    slot: SlotState,
) -> int:
    orch = config.orchestrator
    if index > 0 and orch.stagger_seconds > 0:
        await asyncio.sleep(orch.stagger_seconds * index)

    fires_done = 0
    last_fired_minute = None
    # Claim owners are agent-scoped so the same agent in multiple schedules shares the map.
    owner = f"{agent.name}#{parallel_id}"
    poll = orch.schedule_poll_seconds
    logger.info(
        "schedule loop started: %s agent %s slot %s cron=%r tz=%s (count=%s)",
        schedule.name,
        agent.name,
        parallel_id,
        schedule.cron,
        orch.timezone,
        count,
    )
    _set_slot(state, slot, "waiting_schedule")

    if (
        await _schedule_should_resume_now(
            config,
            schedule,
            agent,
            parallel_id=parallel_id,
            worktrees_dir=worktrees_dir,
            repo_root=repo_root,
            resume_unfinished=resume_unfinished,
        )
        and not shutdown.shutting_down
    ):
        logger.info(
            "schedule %s agent %s slot %s resuming unfinished work at start",
            schedule.name,
            agent.name,
            parallel_id,
        )
        _set_slot(state, slot, "gating")
        if is_composite(agent):
            fired = await _chain_attempt(
                config,
                agent,
                parallel_id=parallel_id,
                ownership=ownership,
                shutdown=shutdown,
                repo_root=repo_root,
                worktrees_dir=worktrees_dir,
                logs_dir=logs_dir,
                apply_step_cooldowns=False,
                resume_unfinished=resume_unfinished,
                state=state,
                slot=slot,
                schedule_name=schedule.name,
            )
        else:
            fired = await _leaf_attempt(
                config,
                agent,
                parallel_id=parallel_id,
                owner=owner,
                ownership=ownership,
                shutdown=shutdown,
                repo_root=repo_root,
                worktrees_dir=worktrees_dir,
                logs_dir=logs_dir,
                worktree_key=f"{schedule.name}-{agent.name}-{parallel_id}",
                resume_unfinished=resume_unfinished,
                state=state,
                slot=slot,
                schedule_name=schedule.name,
            )
        if fired:
            fires_done += 1
            _set_slot(state, slot, "waiting_schedule", runs_completed=fires_done)
            if count is not None and fires_done >= count:
                logger.info(
                    "schedule loop finished: %s agent %s slot %s (%s fires)",
                    schedule.name,
                    agent.name,
                    parallel_id,
                    fires_done,
                )
                return 0
        else:
            _set_slot(state, slot, "waiting_schedule", runs_completed=fires_done)

    while True:
        if shutdown.shutting_down:
            return 0
        if count is not None and fires_done >= count:
            logger.info(
                "schedule loop finished: %s agent %s slot %s (%s fires)",
                schedule.name,
                agent.name,
                parallel_id,
                fires_done,
            )
            return 0

        now = schedule_now(orch.timezone)
        floored = minute_floor(now)
        due = cron_matches(schedule.cron, floored) and floored != last_fired_minute
        if due:
            # Consume the tick before work so overrun skips intervening fires.
            last_fired_minute = floored
            logger.info(
                "schedule %s due for %s slot %s at %s (%s)",
                schedule.name,
                agent.name,
                parallel_id,
                floored.isoformat(timespec="minutes"),
                orch.timezone,
            )
            _set_slot(state, slot, "gating", next_wake_at=None)
            if is_composite(agent):
                fired = await _chain_attempt(
                    config,
                    agent,
                    parallel_id=parallel_id,
                    ownership=ownership,
                    shutdown=shutdown,
                    repo_root=repo_root,
                    worktrees_dir=worktrees_dir,
                    logs_dir=logs_dir,
                    apply_step_cooldowns=False,
                    resume_unfinished=resume_unfinished,
                    state=state,
                    slot=slot,
                    schedule_name=schedule.name,
                )
            else:
                fired = await _leaf_attempt(
                    config,
                    agent,
                    parallel_id=parallel_id,
                    owner=owner,
                    ownership=ownership,
                    shutdown=shutdown,
                    repo_root=repo_root,
                    worktrees_dir=worktrees_dir,
                    logs_dir=logs_dir,
                    worktree_key=f"{schedule.name}-{agent.name}-{parallel_id}",
                    resume_unfinished=resume_unfinished,
                    state=state,
                    slot=slot,
                    schedule_name=schedule.name,
                )
            if fired:
                fires_done += 1
                _set_slot(state, slot, "waiting_schedule", runs_completed=fires_done)
                if count is not None and fires_done >= count:
                    logger.info(
                        "schedule loop finished: %s agent %s slot %s (%s fires)",
                        schedule.name,
                        agent.name,
                        parallel_id,
                        fires_done,
                    )
                    return 0
            else:
                _set_slot(state, slot, "waiting_schedule", runs_completed=fires_done)
                logger.info(
                    "schedule %s agent %s slot %s tick miss (gate/claim); waiting for next cron",
                    schedule.name,
                    agent.name,
                    parallel_id,
                )
        else:
            _set_slot(state, slot, "waiting_schedule", runs_completed=fires_done)

        sleep_for = poll if poll > 0 else 0.2
        _set_slot(state, slot, next_wake_at=_wake_iso(sleep_for))
        await _sleep_interruptible(sleep_for, shutdown)


async def _leaf_attempt(
    config: AppConfig,
    agent: AgentConfig,
    *,
    parallel_id: int,
    owner: str,
    ownership: IssueOwnership,
    shutdown: ShutdownController,
    repo_root: Path,
    worktrees_dir: Path,
    logs_dir: Path,
    worktree_key: str,
    resume_unfinished: bool = True,
    state: DaemonState,
    slot: SlotState,
    schedule_name: str | None = None,
) -> bool:
    """Gate → optional claim → run. Returns True when a run was started."""
    _set_slot(state, slot, "gating")
    passed = await asyncio.to_thread(gate_passes, agent, cwd=repo_root)
    if not passed:
        return False

    issue_label = UNASSIGNED_ISSUE
    claimed: int | None = None
    if agent.parallel_run > 1 and agent.issues is not None:
        _set_slot(state, slot, "claiming")
        claimed_issue = await _claim_issues(
            label=f"{agent.name} slot {parallel_id}",
            owner=owner,
            ownership=ownership,
            command=agent.issues.command,
            repo_root=repo_root,
            config=config,
            agent=agent,
            worktrees_dir=worktrees_dir,
            worktree_key=worktree_key,
            resume_unfinished=resume_unfinished,
        )
        if claimed_issue is None:
            return False
        issue_label, claimed = claimed_issue

    await _execute_run(
        config,
        agent,
        parallel_id=parallel_id,
        issue_label=issue_label,
        claimed=claimed,
        owner=owner,
        ownership=ownership,
        shutdown=shutdown,
        repo_root=repo_root,
        worktrees_dir=worktrees_dir,
        logs_dir=logs_dir,
        worktree_key=worktree_key,
        resume_unfinished=resume_unfinished,
        state=state,
        slot=slot,
        composite=None,
        schedule=schedule_name,
    )
    return True


async def _chain_attempt(
    config: AppConfig,
    agent: AgentConfig,
    *,
    parallel_id: int,
    ownership: IssueOwnership,
    shutdown: ShutdownController,
    repo_root: Path,
    worktrees_dir: Path,
    logs_dir: Path,
    apply_step_cooldowns: bool = True,
    resume_unfinished: bool = True,
    state: DaemonState,
    slot: SlotState,
    schedule_name: str | None = None,
) -> bool:
    """
    Composite gate → ordered steps. Returns True when the composite gate passed
    (one chain pass completed, including all-step skips).
    """
    orch = config.orchestrator
    steps = agent.chain or []
    passed = await asyncio.to_thread(gate_passes, agent, cwd=repo_root)
    if not passed:
        return False

    for step_index, step in enumerate(steps):
        if shutdown.shutting_down:
            return True

        _set_slot(state, slot, "gating", current_step=step.name)
        step_passed = await asyncio.to_thread(gate_passes, step, cwd=repo_root)
        if not step_passed:
            logger.info(
                "%s slot %s step %s gate miss; skipping",
                agent.name,
                parallel_id,
                step.name,
            )
            continue

        issue_label = UNASSIGNED_ISSUE
        claimed: int | None = None
        owner = f"{step.name}#{parallel_id}"
        worktree_key = chain_step_worktree_key(agent.name, parallel_id, step_index, step.name)
        if step.issues is not None:
            _set_slot(state, slot, "claiming", current_step=step.name)
            claimed_issue = await _claim_issues(
                label=f"{agent.name} slot {parallel_id} step {step.name}",
                owner=owner,
                ownership=ownership,
                command=step.issues.command,
                repo_root=repo_root,
                config=config,
                agent=step,
                worktrees_dir=worktrees_dir,
                worktree_key=worktree_key,
                resume_unfinished=resume_unfinished,
            )
            if claimed_issue is None:
                logger.info(
                    "%s slot %s step %s claim miss; skipping",
                    agent.name,
                    parallel_id,
                    step.name,
                )
                continue
            issue_label, claimed = claimed_issue

        await _execute_run(
            config,
            step,
            parallel_id=parallel_id,
            issue_label=issue_label,
            claimed=claimed,
            owner=owner,
            ownership=ownership,
            shutdown=shutdown,
            repo_root=repo_root,
            worktrees_dir=worktrees_dir,
            logs_dir=logs_dir,
            worktree_key=worktree_key,
            resume_unfinished=resume_unfinished,
            state=state,
            slot=slot,
            composite=agent.name,
            schedule=schedule_name,
            step_name=step.name,
        )

        if apply_step_cooldowns:
            step_cooldown = resolved_cooldown_seconds(step, orch)
            if step_cooldown > 0:
                _set_slot(state, slot, "cooldown", next_wake_at=_wake_iso(step_cooldown))
                await _sleep_interruptible(step_cooldown, shutdown)
                _set_slot(state, slot, next_wake_at=None)

    _set_slot(state, slot, current_step=None)
    return True


async def _execute_run(
    config: AppConfig,
    agent: AgentConfig,
    *,
    parallel_id: int,
    issue_label: str,
    claimed: int | None,
    owner: str,
    ownership: IssueOwnership,
    shutdown: ShutdownController,
    repo_root: Path,
    worktrees_dir: Path,
    logs_dir: Path,
    worktree_key: str,
    resume_unfinished: bool = True,
    state: DaemonState,
    slot: SlotState | None = None,
    composite: str | None = None,
    schedule: str | None = None,
    step_name: str | None = None,
) -> None:
    orch = config.orchestrator
    session: WorktreeSession | None = None
    resumed = False
    drop_stale_resumed = False
    made_progress = False
    code = 1
    iterations_run = 0
    preserve = resolved_preserve_unfinished_work(agent, orch)
    preserve_on_zero = resolved_preserve_on_exit_zero(agent, orch)
    ignore_patterns = tuple(resolved_preserve_ignore_patterns(agent, orch))
    run_id, log_path = make_run_identity(logs_dir, agent.name, parallel_id)
    record = RunRecord(
        run_id=run_id,
        agent=agent.name,
        composite=composite,
        schedule=schedule,
        parallel_id=parallel_id,
        provider=agent.provider or None,
        skill=agent.skill or None,
        issue=issue_label,
        status="running",
        started_at=iso_utc(),
        log_path=str(log_path),
    )
    state.start_run(record)
    _set_slot(
        state,
        slot,
        "running",
        current_run_id=run_id,
        current_issue=issue_label,
        current_step=step_name,
    )
    try:
        if orch.pull_before_run:
            await asyncio.to_thread(pull_repo, repo_root, orch.default_branch)
        if preserve and resume_unfinished:
            session = await _find_slot_resumable(
                config,
                agent,
                worktrees_dir=worktrees_dir,
                worktree_key=worktree_key,
                repo_root=repo_root,
                resume_unfinished=resume_unfinished,
            )
            if session is not None:
                resumed = True
                logger.info(
                    "%s slot %s resuming unfinished worktree %s (branch %s)",
                    agent.name,
                    parallel_id,
                    session.path,
                    session.branch,
                )
        if session is None:
            session = await asyncio.to_thread(
                create_worktree,
                repo_root,
                worktrees_dir,
                worktree_key,
                base_branch=orch.default_branch,
            )
        record.resumed = resumed
        record.workdir = str(session.path)
        record.branch = session.branch
        session.preserve_unfinished = preserve
        session.ignore_patterns = ignore_patterns
        if not resumed or read_resume_issue(session) != issue_label:
            write_resume_issue(session, issue_label)
        shutdown.register_worktree(session)
        wt_session = session
        provider_template = config.providers.get(agent.provider) or []
        soft_interrupt = is_agy_command(provider_template) or is_cmd_command(provider_template)

        def on_pid(pid: int) -> None:
            record.pid = pid
            shutdown.register_pid(pid, soft_interrupt=soft_interrupt)

        def on_pid_done(pid: int) -> None:
            shutdown.unregister_pid(pid)

        def on_opencode_session(session_id: str, *, wt: WorktreeSession = wt_session) -> None:
            binary = "opencode"
            template = config.providers.get(agent.provider) or []
            if template:
                binary = template[0]
            shutdown.register_opencode_session(
                OpenCodeSessionRef(
                    session_id=session_id,
                    cwd=wt.path,
                    binary=binary,
                )
            )

        def on_opencode_session_done(session_id: str) -> None:
            shutdown.unregister_opencode_session(session_id)

        base_prompt = render_agent_prompt(agent.prompt, parallel_id=parallel_id, issue=issue_label)
        is_cmd = is_cmd_command(provider_template)
        max_iterations = 1 + resolved_max_continuations(agent, orch) if is_cmd else 1
        no_progress_limit = resolved_max_no_progress_continuations(agent, orch) if is_cmd else 0
        start_fp = (
            await asyncio.to_thread(
                worktree_fingerprint, session.path, ignore_patterns=ignore_patterns
            )
            if resumed or (is_cmd and no_progress_limit > 0)
            else None
        )
        prev_fp = start_fp
        no_progress_streak = 0
        code = 1
        for iteration in range(1, max_iterations + 1):
            iterations_run = iteration
            if iteration == 1 and resumed:
                prompt = build_resume_prompt(base_prompt)
            elif iteration == 1:
                prompt = base_prompt
            else:
                prompt = build_continuation_prompt(
                    base_prompt,
                    iteration=iteration,
                    max_iterations=max_iterations,
                )
            running = replace(agent, prompt=prompt)
            code = await asyncio.to_thread(
                run_skill_once,
                running,
                config,
                workdir=session.path,
                logs_dir=logs_dir,
                repo_root=repo_root,
                on_pid=on_pid,
                on_pid_done=on_pid_done,
                on_opencode_session=on_opencode_session,
                on_opencode_session_done=on_opencode_session_done,
                parallel_id=parallel_id,
                issue=issue_label,
                log_path=log_path,
                append_log=iteration > 1,
            )
            if (
                is_cmd
                and code == EXIT_MAX_TURNS_REACHED
                and iteration < max_iterations
                and not shutdown.shutting_down
            ):
                if no_progress_limit > 0:
                    curr_fp = await asyncio.to_thread(
                        worktree_fingerprint, session.path, ignore_patterns=ignore_patterns
                    )
                    if prev_fp is not None and curr_fp is not None and curr_fp == prev_fp:
                        no_progress_streak += 1
                    else:
                        no_progress_streak = 0
                        prev_fp = curr_fp
                    if no_progress_streak >= no_progress_limit:
                        logger.warning(
                            "%s slot %s hit cmd max turns with no worktree progress "
                            "(%s/%s); stopping",
                            agent.name,
                            parallel_id,
                            no_progress_streak,
                            no_progress_limit,
                        )
                        break
                logger.info(
                    "%s slot %s hit cmd max turns (exit %s); continuing (iteration %s/%s)",
                    agent.name,
                    parallel_id,
                    code,
                    iteration + 1,
                    max_iterations,
                )
                continue
            break
        if resumed and not shutdown.shutting_down:
            end_fp = await asyncio.to_thread(
                worktree_fingerprint, session.path, ignore_patterns=ignore_patterns
            )
            if start_fp is not None and end_fp is not None:
                if end_fp == start_fp:
                    if code == 0:
                        drop_stale_resumed = True
                        logger.info(
                            "%s slot %s resumed run exited 0 with no worktree changes; "
                            "deleting worktree %s (branch %s)",
                            agent.name,
                            parallel_id,
                            session.path,
                            session.branch,
                        )
                else:
                    made_progress = True
        if code != 0:
            logger.error("%s slot %s run exited %s", agent.name, parallel_id, code)
        else:
            logger.info("%s slot %s run completed ok", agent.name, parallel_id)
    except Exception:
        logger.exception("%s slot %s run failed", agent.name, parallel_id)
    finally:
        try:
            if claimed is not None:
                await ownership.release(owner)
        finally:
            if session is not None:
                should_preserve = (
                    not drop_stale_resumed
                    and session.preserve_unfinished
                    and (code != 0 or shutdown.shutting_down or preserve_on_zero)
                    and worktree_has_unfinished_work(session)
                )
                record.workdir = str(session.path)
                record.branch = session.branch
                record.worktree_preserved = should_preserve
                if should_preserve:
                    if not resumed or made_progress:
                        await asyncio.to_thread(touch_resume_meta, session)
                    logger.info(
                        "%s slot %s preserving unfinished worktree %s (branch %s)",
                        agent.name,
                        parallel_id,
                        session.path,
                        session.branch,
                    )
                else:
                    await asyncio.to_thread(delete_worktree, session)
                shutdown.unregister_worktree(session)
            try:
                record.exit_code = code
                record.iterations = max(1, iterations_run)
                record.status = "succeeded" if code == 0 else "failed"
                record.usage = find_usage_for_log(logs_dir, str(log_path))
                state.finish_run(record, logs_dir)
            except Exception:
                logger.exception("failed to record run %s", run_id)
            _set_slot(
                state,
                slot,
                "idle",
                current_run_id=None,
                current_issue=None,
                current_step=None,
                last_run_at=record.finished_at,
                last_exit_code=code,
                next_wake_at=None,
            )


async def _sleep_interruptible(seconds: float, shutdown: ShutdownController) -> None:
    if seconds <= 0:
        return
    end = asyncio.get_event_loop().time() + seconds
    while asyncio.get_event_loop().time() < end:
        if shutdown.shutting_down:
            return
        await asyncio.sleep(min(0.2, end - asyncio.get_event_loop().time()))
