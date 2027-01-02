"""Fast control CLI for agent-orc daemons (stdlib-only startup)."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_orc import client
from agent_orc.client import ApiError, DaemonNotRunning
from agent_orc.housekeeping import run_housekeeping as run_housekeeping_local
from agent_orc.state import (
    SCHEMA_VERSION,
    compute_stats,
    load_runs_ledger,
    parse_since,
    read_log_slice,
    read_log_tail,
)
from agent_orc.worktree import inspect_worktrees

_GLOBAL_FLAGS = {
    "--repo-root": "repo_root",
    "--config-dir": "config_dir",
    "--timeout": "timeout",
    "--json": "json",
}


class CtlUsageError(Exception):
    """CLI usage or config error (exit code 2)."""


class CtlError(Exception):
    """Operational CLI error (default exit code 1)."""

    def __init__(self, message: str, *, exit_code: int = 1) -> None:
        super().__init__(message)
        self.exit_code = exit_code


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise CtlUsageError(message)


@dataclass
class Result:
    exit_code: int = 0
    payload: dict[str, Any] | None = None
    text: str | None = None
    handled: bool = False


def build_parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(
        prog="orcctl",
        description="Control a running agent-orc daemon.",
    )
    parser.add_argument(
        "--repo-root",
        metavar="PATH",
        default=argparse.SUPPRESS,
        help="Target git repository root (default: cwd)",
    )
    parser.add_argument(
        "--config-dir",
        metavar="PATH",
        default=argparse.SUPPRESS,
        help="Directory containing config.yaml/daemon.json (default: <repo-root>/.orc)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Machine-readable JSON output",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        metavar="SECONDS",
        default=argparse.SUPPRESS,
        help="HTTP timeout in seconds (default: 10)",
    )

    sub = parser.add_subparsers(dest="command", required=True, parser_class=_ArgumentParser)
    sub.add_parser("status", help="Show daemon health and active runs")

    p_slots = sub.add_parser("slots", help="List daemon slots")
    p_slots.add_argument("--agent")
    p_slots.add_argument("--state")

    sub.add_parser("worktrees", help="List worktrees (live or offline)")

    p_runs = sub.add_parser("runs", help="List recent runs (live or offline)")
    p_runs.add_argument("--agent")
    p_runs.add_argument("--status")
    p_runs.add_argument("--issue")
    p_runs.add_argument("--since")
    p_runs.add_argument("--limit", type=int, default=50)

    p_stats = sub.add_parser("stats", help="Aggregate run and token usage stats")
    p_stats.add_argument("--agent")
    p_stats.add_argument("--since")

    p_logs = sub.add_parser("logs", help="Show or follow a run log")
    p_logs.add_argument("run_id")
    p_logs.add_argument("--tail", type=int, default=None)
    p_logs.add_argument("--offset", type=int, default=None)
    p_logs.add_argument("--limit", type=int, default=None)
    p_logs.add_argument("--follow", action="store_true")

    p_events = sub.add_parser("events", help="Stream daemon events")
    p_events.add_argument("--topics")
    p_events.add_argument("--limit", type=int, default=None)

    p_config = sub.add_parser("config", help="Inspect effective configuration")
    config_sub = p_config.add_subparsers(
        dest="config_command", required=True, parser_class=_ArgumentParser
    )
    config_sub.add_parser("show", help="Show effective configuration")

    p_hk = sub.add_parser("housekeeping", help="Log cleanup and ledger compaction")
    hk_sub = p_hk.add_subparsers(
        dest="housekeeping_command", required=True, parser_class=_ArgumentParser
    )
    hk_sub.add_parser("run", help="Run housekeeping now")
    return parser


def _split_global_flags(argv: list[str]) -> tuple[dict[str, Any], list[str]]:
    """Extract global flags wherever they appear before an optional `--`."""
    opts: dict[str, Any] = {
        "repo_root": None,
        "config_dir": None,
        "timeout": 10.0,
        "json": False,
    }
    rest: list[str] = []
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--":
            rest.append(token)
            rest.extend(argv[index + 1 :])
            break
        matched = False
        for flag, dest in _GLOBAL_FLAGS.items():
            if token == flag:
                if flag == "--json":
                    opts[dest] = True
                    index += 1
                    matched = True
                    break
                if index + 1 >= len(argv):
                    raise CtlUsageError(f"{flag} requires a value")
                raw_value = argv[index + 1]
                index += 2
                matched = True
                opts[dest] = _parse_global_value(flag, raw_value)
                break
            if token.startswith(flag + "="):
                raw_value = token.split("=", 1)[1]
                index += 1
                matched = True
                opts[dest] = (
                    raw_value.strip().lower() not in {"0", "false", "no", "off"}
                    if flag == "--json"
                    else _parse_global_value(flag, raw_value)
                )
                break
        if not matched:
            rest.append(token)
            index += 1
    if float(opts["timeout"]) <= 0:
        raise CtlUsageError("--timeout must be > 0")
    return opts, rest


def _parse_global_value(flag: str, raw_value: str) -> Any:
    if flag != "--timeout":
        return raw_value
    try:
        return float(raw_value)
    except ValueError:
        raise CtlUsageError(f"--timeout must be a number: {raw_value}") from None


def _ok_payload(**extra: Any) -> dict[str, Any]:
    return {"schema_version": SCHEMA_VERSION, "ok": True, **extra}


def _emit_error(message: str, exit_code: int, json_mode: bool) -> int:
    if json_mode:
        body = {
            "schema_version": SCHEMA_VERSION,
            "ok": False,
            "error": message,
            "exit_code": exit_code,
        }
        print(json.dumps(body, ensure_ascii=False))
    else:
        print(f"orcctl: {message}", file=sys.stderr)
    return exit_code


def _load_config_offline(config_dir: Path) -> Any:
    from agent_orc.config import ConfigError, load_config

    try:
        return load_config(config_dir)
    except ConfigError as exc:
        raise CtlUsageError(str(exc)) from exc


def _resolve_under_root(root: Path, value: str) -> Path:
    candidate = Path(value)
    if not candidate.is_absolute():
        candidate = root / candidate
    return candidate.resolve()


def _offline_logs_dir(args: argparse.Namespace, config: Any | None = None) -> Path:
    if config is None:
        config = _load_config_offline(args.config_dir)
    return _resolve_under_root(args.repo_root, config.orchestrator.logs_dir)


def _parse_since_arg(value: str | None) -> Any:
    if not value:
        return None
    try:
        return parse_since(value)
    except ValueError as exc:
        raise CtlUsageError(str(exc)) from exc


def _validate_non_negative(name: str, value: int | None) -> None:
    if value is not None and value < 0:
        raise CtlUsageError(f"{name} must be >= 0")


def _format_run_line(run: dict[str, Any]) -> str:
    parts = [
        f"{run.get('run_id')}",
        f"agent={run.get('agent')}",
        f"status={run.get('status')}",
        f"exit={run.get('exit_code')}",
    ]
    if run.get("issue") is not None:
        parts.append(f"issue={run.get('issue')}")
    if run.get("duration_seconds") is not None:
        parts.append(f"duration={round(float(run['duration_seconds']), 2)}s")
    if run.get("turn_count"):
        parts.append(f"turns={run.get('turn_count')}")
    if run.get("idle_seconds") is not None:
        parts.append(f"idle={round(float(run['idle_seconds']), 1)}s")
    if run.get("current_activity"):
        parts.append(f"activity={run.get('current_activity')}")
    return " ".join(parts)


def _format_slot(slot: dict[str, Any]) -> str:
    parts = [
        f"{slot.get('slot_id')}",
        f"state={slot.get('state')}",
        f"agent={slot.get('agent')}",
        f"kind={slot.get('kind')}",
    ]
    if slot.get("schedule"):
        parts.append(f"schedule={slot.get('schedule')}")
    if slot.get("current_run_id"):
        parts.append(f"run={slot.get('current_run_id')}")
    if slot.get("current_issue"):
        parts.append(f"issue={slot.get('current_issue')}")
    if slot.get("current_step"):
        parts.append(f"step={slot.get('current_step')}")
    parts.append(f"runs={slot.get('runs_completed', 0)}")
    if slot.get("paused"):
        parts.append("paused=true")
    if slot.get("draining"):
        parts.append("draining=true")
    return " ".join(parts)


def _format_worktree(info: dict[str, Any]) -> str:
    return (
        f"{info.get('name')} branch={info.get('branch')} active={info.get('active')} "
        f"dirty={info.get('dirty_files')} untracked={info.get('untracked_files')} "
        f"ahead={info.get('commits_ahead')} issue={info.get('issue') or '-'} "
        f"age={round(float(info.get('age_seconds') or 0.0), 1)}s"
    )


def _format_stats(stats: dict[str, Any]) -> str:
    avg = stats.get("average_duration_seconds")
    lines = [
        (
            f"runs: total={stats.get('runs_total', 0)} "
            f"succeeded={stats.get('runs_succeeded', 0)} "
            f"failed={stats.get('runs_failed', 0)} "
            f"cancelled={stats.get('runs_cancelled', 0)}"
        ),
        (
            f"duration: total={round(float(stats.get('duration_seconds') or 0.0), 2)}s "
            f"avg={round(float(avg), 2) if avg is not None else 'n/a'}s"
        ),
        (
            f"tokens: input={stats.get('input_tokens', 0)} "
            f"output={stats.get('output_tokens', 0)} "
            f"total={stats.get('total_tokens', 0)} "
            f"cost_usd={round(float(stats.get('cost_usd') or 0.0), 6)}"
        ),
    ]
    for agent, bucket in (stats.get("by_agent") or {}).items():
        lines.append(
            f"agent {agent}: runs={bucket.get('runs', 0)} "
            f"tokens={bucket.get('total_tokens', 0)} "
            f"cost_usd={round(float(bucket.get('cost_usd') or 0.0), 6)}"
        )
    return "\n".join(lines)


def _format_report(report: dict[str, Any]) -> str:
    return (
        f"housekeeping: retention_days={report.get('retention_days')} "
        f"removed_logs={report.get('removed_logs', 0)} "
        f"removed_sidecars={report.get('removed_sidecars', 0)} "
        f"removed_backups={report.get('removed_orchestrator_backups', 0)} "
        f"compacted_runs={report.get('compacted_runs', 0)} "
        f"skipped_active={report.get('skipped_active', 0)}"
    )


def _format_event(event: dict[str, Any]) -> str:
    payload = event.get("payload")
    if isinstance(payload, (dict, list)):
        payload_text = json.dumps(payload, ensure_ascii=False, default=str)
    else:
        payload_text = str(payload)
    return f"[{event.get('ts')}] {event.get('topic')}: {payload_text}"


def _cmd_status(args: argparse.Namespace) -> Result:
    payload = client.get_health(args.config_dir, timeout=args.timeout)
    lines = [
        (
            f"daemon: running pid={payload.get('pid')} host={payload.get('host')} "
            f"port={payload.get('port')} version={payload.get('version')}"
        ),
        f"repo: {payload.get('repo_root')}",
        (
            f"uptime: {payload.get('uptime_seconds')}s "
            f"slots: {payload.get('slots_total')} "
            f"active_runs: {len(payload.get('active_runs') or [])}"
        ),
        f"housekeeping: {payload.get('last_housekeeping') or 'never'}",
    ]
    if payload.get("daemon_paused"):
        lines.append("paused: daemon")
    by_state = payload.get("slots_by_state") or {}
    if by_state:
        summary = ", ".join(f"{key}={value}" for key, value in sorted(by_state.items()))
        lines.append(f"slot states: {summary}")
    for run in payload.get("active_runs") or []:
        lines.append(f"active run: {_format_run_line(run)}")
    return Result(payload=payload, text="\n".join(lines) + "\n")


def _cmd_slots(args: argparse.Namespace) -> Result:
    payload = client.get_slots(
        args.config_dir, agent=args.agent, state=args.state, timeout=args.timeout
    )
    slots = payload.get("slots") or []
    if not slots:
        text = "no slots\n"
    else:
        text = "\n".join(_format_slot(slot) for slot in slots) + "\n"
    return Result(payload=payload, text=text)


def _offline_worktrees(args: argparse.Namespace) -> dict[str, Any]:
    config = _load_config_offline(args.config_dir)
    worktrees_dir = _resolve_under_root(args.repo_root, config.orchestrator.worktrees_dir)
    infos = inspect_worktrees(
        worktrees_dir,
        args.repo_root,
        ignore_patterns=tuple(config.orchestrator.preserve_ignore_patterns),
    )
    return _ok_payload(
        worktrees=[info.to_dict() for info in infos],
        total=len(infos),
        offline=True,
    )


def _cmd_worktrees(args: argparse.Namespace) -> Result:
    try:
        payload = client.get_worktrees(args.config_dir, timeout=args.timeout)
    except DaemonNotRunning:
        payload = _offline_worktrees(args)
    items = payload.get("worktrees") or []
    if not items:
        text = "no worktrees\n"
    else:
        text = "\n".join(_format_worktree(item) for item in items) + "\n"
    return Result(payload=payload, text=text)


def _cmd_runs(args: argparse.Namespace) -> Result:
    _validate_non_negative("--limit", args.limit)
    since_dt = _parse_since_arg(args.since)
    try:
        payload = client.get_runs(
            args.config_dir,
            agent=args.agent,
            status=args.status,
            issue=args.issue,
            since=args.since,
            limit=args.limit,
            timeout=args.timeout,
        )
    except DaemonNotRunning:
        logs_dir = _offline_logs_dir(args)
        rows = load_runs_ledger(
            logs_dir,
            agent=args.agent,
            status=args.status,
            issue=args.issue,
            since=since_dt,
        )
        total = len(rows)
        limit = args.limit if args.limit is not None else 50
        page = rows[:limit] if limit > 0 else []
        payload = _ok_payload(runs=page, total=total, limit=limit, offset=0, offline=True)
    rows = payload.get("runs") or []
    if not rows:
        text = "no runs\n"
    else:
        text = "\n".join(_format_run_line(row) for row in rows) + "\n"
    return Result(payload=payload, text=text)


def _cmd_stats(args: argparse.Namespace) -> Result:
    since_dt = _parse_since_arg(args.since)
    try:
        payload = client.get_stats(
            args.config_dir, agent=args.agent, since=args.since, timeout=args.timeout
        )
    except DaemonNotRunning:
        logs_dir = _offline_logs_dir(args)
        stats = compute_stats(logs_dir, agent=args.agent, since=since_dt)
        payload = _ok_payload(stats=stats, offline=True)
    stats = payload.get("stats") or {}
    return Result(payload=payload, text=_format_stats(stats) + "\n")


def _offline_run_logs(args: argparse.Namespace) -> dict[str, Any]:
    config = _load_config_offline(args.config_dir)
    logs_dir = _offline_logs_dir(args, config=config)
    record: dict[str, Any] | None = None
    for row in load_runs_ledger(logs_dir):
        if str(row.get("run_id")) == args.run_id:
            record = row
            break
    if record is None:
        raise CtlError(f"unknown run: {args.run_id}")
    log_raw = record.get("log_path")
    if not isinstance(log_raw, str) or not log_raw:
        raise CtlError(f"run has no log file: {args.run_id}")
    resolved = Path(log_raw).resolve()
    if not resolved.is_relative_to(logs_dir.resolve()):
        raise CtlError("log path is outside the logs directory")
    if not resolved.is_file():
        raise CtlError(f"log file not found: {args.run_id}")
    size = resolved.stat().st_size
    if args.offset is not None:
        limit = args.limit if args.limit is not None else 65536
        data, actual_offset = read_log_slice(resolved, args.offset, limit)
        content = data.decode("utf-8", errors="replace")
        return _ok_payload(
            run_id=args.run_id,
            content=content,
            offset=actual_offset,
            length=len(data),
            total_bytes=size,
            lines=content.count("\n"),
            truncated=False,
            offline=True,
        )
    tail = args.tail if args.tail is not None else 200
    content, start_offset = read_log_tail(resolved, tail)
    return _ok_payload(
        run_id=args.run_id,
        content=content,
        offset=start_offset,
        length=len(content.encode("utf-8")),
        total_bytes=size,
        lines=content.count("\n"),
        truncated=start_offset > 0,
        offline=True,
    )


def _cmd_logs(args: argparse.Namespace) -> Result:
    _validate_non_negative("--tail", args.tail)
    _validate_non_negative("--offset", args.offset)
    _validate_non_negative("--limit", args.limit)
    if args.follow:
        iterator = client.follow_run_logs(
            args.config_dir,
            args.run_id,
            tail=args.tail,
            offset=args.offset,
            limit=args.limit,
        )
        try:
            for event in iterator:
                if args.json:
                    print(json.dumps(event, ensure_ascii=False, default=str), flush=True)
                else:
                    content = event.get("content")
                    if content:
                        sys.stdout.write(content)
                        sys.stdout.flush()
        except KeyboardInterrupt:
            pass
        finally:
            close = getattr(iterator, "close", None)
            if callable(close):
                close()
        return Result(handled=True)
    try:
        payload = client.get_run_logs(
            args.config_dir,
            args.run_id,
            tail=args.tail,
            offset=args.offset,
            limit=args.limit,
            timeout=args.timeout,
        )
    except DaemonNotRunning:
        payload = _offline_run_logs(args)
    return Result(payload=payload, text=payload.get("content") or "")


def _cmd_events(args: argparse.Namespace) -> Result:
    _validate_non_negative("--limit", args.limit)
    if args.limit == 0:
        return Result(handled=True)
    iterator = client.follow_events(args.config_dir, topics=args.topics)
    count = 0
    try:
        for event in iterator:
            if args.json:
                print(json.dumps(event, ensure_ascii=False, default=str), flush=True)
            else:
                print(_format_event(event), flush=True)
            count += 1
            if args.limit is not None and count >= args.limit:
                break
    except KeyboardInterrupt:
        pass
    finally:
        close = getattr(iterator, "close", None)
        if callable(close):
            close()
    return Result(handled=True)


def _cmd_config_show(args: argparse.Namespace) -> Result:
    try:
        payload = client.get_config(args.config_dir, timeout=args.timeout)
    except DaemonNotRunning:
        config = _load_config_offline(args.config_dir)
        from agent_orc.config import app_config_to_dict

        payload = _ok_payload(config=app_config_to_dict(config), overrides={}, offline=True)
    text: str | None = None
    if not args.json:
        import yaml

        text = yaml.safe_dump(
            payload.get("config") or {},
            sort_keys=False,
            default_flow_style=False,
        )
    return Result(payload=payload, text=text)


def _cmd_housekeeping_run(args: argparse.Namespace) -> Result:
    try:
        payload = client.run_housekeeping(args.config_dir, timeout=args.timeout)
    except DaemonNotRunning:
        config = _load_config_offline(args.config_dir)
        logs_dir = _offline_logs_dir(args, config=config)
        report = run_housekeeping_local(
            logs_dir,
            retention_days=config.orchestrator.log_retention_days,
        )
        payload = _ok_payload(report=report.to_dict(), offline=True)
    report = payload.get("report") or {}
    return Result(payload=payload, text=_format_report(report) + "\n")


def _dispatch(args: argparse.Namespace) -> Result:
    command = args.command
    if command == "status":
        return _cmd_status(args)
    if command == "slots":
        return _cmd_slots(args)
    if command == "worktrees":
        return _cmd_worktrees(args)
    if command == "runs":
        return _cmd_runs(args)
    if command == "stats":
        return _cmd_stats(args)
    if command == "logs":
        return _cmd_logs(args)
    if command == "events":
        return _cmd_events(args)
    if command == "config":
        if args.config_command == "show":
            return _cmd_config_show(args)
        raise CtlUsageError(f"unknown config command: {args.config_command}")
    if command == "housekeeping":
        if args.housekeeping_command == "run":
            return _cmd_housekeeping_run(args)
        raise CtlUsageError(f"unknown housekeeping command: {args.housekeeping_command}")
    raise CtlUsageError(f"unknown command: {command}")


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    json_hint = any(token == "--json" or token.startswith("--json=") for token in raw_argv)
    try:
        globals_, rest = _split_global_flags(raw_argv)
    except CtlUsageError as exc:
        return _emit_error(str(exc), 2, json_hint)
    json_mode = bool(globals_["json"])
    try:
        args = build_parser().parse_args(rest)
    except CtlUsageError as exc:
        return _emit_error(str(exc), 2, json_mode)
    repo_root = globals_["repo_root"]
    args.repo_root = Path(repo_root).resolve() if repo_root else Path.cwd().resolve()
    config_dir = globals_["config_dir"]
    args.config_dir = Path(config_dir).resolve() if config_dir else args.repo_root / ".orc"
    args.timeout = globals_["timeout"]
    args.json = json_mode
    try:
        result = _dispatch(args)
    except CtlUsageError as exc:
        return _emit_error(str(exc), 2, json_mode)
    except CtlError as exc:
        return _emit_error(str(exc), exc.exit_code, json_mode)
    except DaemonNotRunning as exc:
        return _emit_error(str(exc), 4, json_mode)
    except ApiError as exc:
        return _emit_error(exc.message, 3 if exc.status == 409 else 1, json_mode)
    except KeyboardInterrupt:
        return 0
    except Exception as exc:
        return _emit_error(str(exc), 1, json_mode)
    if result.handled:
        return result.exit_code
    if json_mode:
        payload = result.payload if result.payload is not None else _ok_payload()
        print(json.dumps(payload, ensure_ascii=False, default=str))
    elif result.text:
        sys.stdout.write(result.text)
        if not result.text.endswith("\n"):
            sys.stdout.write("\n")
    return result.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
