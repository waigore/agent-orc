"""Daemon runtime state, run ledger persistence, and discovery file helpers."""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
from collections import deque
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from agent_orc import messaging

logger = logging.getLogger("agent_orc.state")

SCHEMA_VERSION = 1
RUNS_LEDGER_NAME = "runs.jsonl"
USAGE_LEDGER_NAME = "usage.jsonl"
DAEMON_DISCOVERY_NAME = "daemon.json"

_RELATIVE_SINCE_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([smhd])\s*$", re.IGNORECASE)
_SINCE_UNITS = {"s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}


def utc_now() -> datetime:
    return datetime.now(UTC)


def iso_utc(value: datetime | str | None = None) -> str:
    """Format a datetime (or 'now') as ISO-8601 UTC with a trailing Z."""
    if value is None:
        value = utc_now()
    if isinstance(value, str):
        parsed = parse_iso_utc(value)
        if parsed is None:
            return value
        value = parsed
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def parse_iso_utc(value: str | None) -> datetime | None:
    """Parse an ISO-8601 timestamp into an aware UTC datetime (None if invalid)."""
    if not value or not isinstance(value, str):
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def parse_since(value: str | None, *, now: datetime | None = None) -> datetime | None:
    """Parse an ISO timestamp or relative duration like 30m/24h/7d into UTC."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    ref = now or utc_now()
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=UTC)
    match = _RELATIVE_SINCE_RE.match(text)
    if match:
        amount = float(match.group(1))
        unit = match.group(2).lower()
        return ref - timedelta(seconds=amount * _SINCE_UNITS[unit])
    parsed = parse_iso_utc(text)
    if parsed is None:
        raise ValueError(f"invalid since value: {value!r}")
    return parsed


def safe_agent_key(agent_name: str) -> str:
    return agent_name.replace("/", "-").replace(":", "-")


def make_run_identity(
    logs_dir: Path,
    agent_name: str,
    parallel_id: int,
    *,
    stamp: str | None = None,
) -> tuple[str, Path]:
    """Return the deterministic run_id and log path for one run."""
    ts = stamp or datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    safe = safe_agent_key(agent_name)
    directory = Path(logs_dir) / safe
    directory.mkdir(parents=True, exist_ok=True)
    log_path = directory / f"run-{parallel_id}-{ts}.log"
    run_id = f"{safe}-{parallel_id}-{ts}"
    return run_id, log_path


@dataclass
class SlotState:
    """In-memory view of one parallel slot."""

    slot_id: str
    agent: str
    parallel_id: int
    kind: str = "leaf"
    schedule: str | None = None
    state: str = "starting"
    paused: bool = False
    draining: bool = False
    current_run_id: str | None = None
    current_issue: str | None = None
    current_step: str | None = None
    runs_completed: int = 0
    consecutive_misses: int = 0
    next_wake_at: str | None = None
    last_run_at: str | None = None
    last_exit_code: int | None = None
    updated_at: str = field(default_factory=iso_utc)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RunRecord:
    """One run lifecycle record persisted to runs.jsonl when finished."""

    run_id: str
    agent: str
    composite: str | None = None
    schedule: str | None = None
    parallel_id: int = 1
    provider: str | None = None
    skill: str | None = None
    issue: str | None = None
    status: str = "running"
    exit_code: int | None = None
    started_at: str = field(default_factory=iso_utc)
    finished_at: str | None = None
    duration_seconds: float | None = None
    workdir: str | None = None
    branch: str | None = None
    log_path: str | None = None
    resumed: bool = False
    worktree_preserved: bool = False
    iterations: int = 1
    pid: int | None = None
    usage: dict[str, Any] | None = None
    trace_mode: str = "raw"
    turn_count: int = 0
    tool_calls: int = 0
    error_count: int = 0
    last_event_at: str | None = None
    idle_seconds: float | None = None
    current_activity: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class DaemonState:
    """Live daemon state shared by the supervisor and control API."""

    def __init__(self, *, recent_limit: int = 200) -> None:
        self.slots: dict[str, SlotState] = {}
        self.active_runs: dict[str, RunRecord] = {}
        self.recent_runs: deque[RunRecord] = deque(maxlen=recent_limit)
        self.last_housekeeping: str | None = None
        self.daemon_paused: bool = False

    def register_slot(self, slot: SlotState) -> None:
        slot.updated_at = iso_utc()
        self.slots[slot.slot_id] = slot
        messaging.publish("slot.state", slot.to_dict())

    def update_slot(self, slot: SlotState) -> None:
        slot.updated_at = iso_utc()
        self.slots.setdefault(slot.slot_id, slot)
        messaging.publish("slot.state", slot.to_dict())

    def remove_slot(self, slot_id: str) -> None:
        slot = self.slots.pop(slot_id, None)
        if slot is not None:
            slot.state = "stopped"
            slot.updated_at = iso_utc()
            messaging.publish("slot.state", slot.to_dict())

    def active_log_paths(self) -> set[Path]:
        paths: set[Path] = set()
        for record in self.active_runs.values():
            if record.log_path:
                try:
                    paths.add(Path(record.log_path).resolve())
                except OSError:
                    continue
        return paths

    def active_worktree_paths(self) -> set[Path]:
        paths: set[Path] = set()
        for record in self.active_runs.values():
            if record.workdir:
                paths.add(Path(record.workdir).resolve())
        return paths

    def start_run(self, record: RunRecord) -> None:
        self.active_runs[record.run_id] = record
        messaging.publish("run.start", record.to_dict())

    def finish_run(self, record: RunRecord, logs_dir: Path) -> RunRecord:
        finished = utc_now()
        if record.finished_at is None:
            record.finished_at = iso_utc(finished)
        if record.duration_seconds is None:
            started = parse_iso_utc(record.started_at)
            if started is not None:
                record.duration_seconds = max(0.0, (finished - started).total_seconds())
        self.active_runs.pop(record.run_id, None)
        self.recent_runs.append(record)
        append_run_record(logs_dir, record.to_dict())
        messaging.publish("run.end", record.to_dict())
        return record


def runs_ledger_path(logs_dir: Path) -> Path:
    return Path(logs_dir) / RUNS_LEDGER_NAME


def append_run_record(logs_dir: Path, row: dict[str, Any]) -> Path:
    """Append one JSON object + newline to ``{logs_dir}/runs.jsonl``."""
    path = runs_ledger_path(logs_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False, separators=(",", ":"), default=str) + "\n")
    return path


def _iter_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not path.is_file():
        return rows
    try:
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                text = line.strip()
                if not text:
                    continue
                try:
                    obj = json.loads(text)
                except json.JSONDecodeError:
                    logger.debug("skipping corrupt JSONL line in %s", path)
                    continue
                if isinstance(obj, dict):
                    rows.append(obj)
    except OSError:
        return rows
    return rows


def _coerce_since(since: datetime | str | None) -> datetime | None:
    if since is None:
        return None
    if isinstance(since, datetime):
        return since if since.tzinfo is not None else since.replace(tzinfo=UTC)
    return parse_since(str(since))


def run_matches(
    row: dict[str, Any],
    *,
    agent: str | None = None,
    status: str | None = None,
    issue: str | None = None,
    since: datetime | None = None,
) -> bool:
    """True when a run row satisfies the given filters."""
    if agent is not None and str(row.get("agent")) != agent:
        return False
    if status is not None and str(row.get("status")) != status:
        return False
    if issue is not None and str(row.get("issue")) != issue:
        return False
    if since is not None:
        started = parse_iso_utc(row.get("started_at"))
        if started is None or started < since:
            return False
    return True


def _run_sort_key(row: dict[str, Any]) -> tuple[str, str]:
    return (str(row.get("started_at") or ""), str(row.get("run_id") or ""))


def load_runs_ledger(
    logs_dir: Path,
    *,
    agent: str | None = None,
    status: str | None = None,
    issue: str | None = None,
    since: datetime | str | None = None,
) -> list[dict[str, Any]]:
    """Read finished runs from runs.jsonl (newest first), tolerating corrupt lines."""
    since_dt = _coerce_since(since)
    rows = _iter_jsonl(runs_ledger_path(logs_dir))
    filtered = [
        row
        for row in rows
        if run_matches(row, agent=agent, status=status, issue=issue, since=since_dt)
    ]
    filtered.sort(key=_run_sort_key, reverse=True)
    return filtered


def find_usage_for_log(logs_dir: Path, log_path: str | Path) -> dict[str, Any] | None:
    """Return the newest usage ledger row matching the given run log path."""
    if not log_path:
        return None
    target = str(log_path)
    try:
        resolved_target = str(Path(log_path).resolve())
    except OSError:
        resolved_target = target
    rows = _iter_jsonl(Path(logs_dir) / USAGE_LEDGER_NAME)
    for row in reversed(rows):
        log = row.get("log")
        if not isinstance(log, str):
            continue
        if log == target:
            return row
        try:
            if str(Path(log).resolve()) == resolved_target:
                return row
        except OSError:
            continue
    return None


def _number(value: Any) -> float:
    if isinstance(value, bool) or value is None:
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _empty_bucket() -> dict[str, Any]:
    return {
        "runs": 0,
        "succeeded": 0,
        "failed": 0,
        "cancelled": 0,
        "duration_seconds": 0.0,
        "input_tokens": 0,
        "output_tokens": 0,
        "total_tokens": 0,
        "cost_usd": 0.0,
        "usage_rows": 0,
    }


def _accumulate_usage(bucket: dict[str, Any], row: dict[str, Any]) -> None:
    input_tokens = _number(row.get("input_tokens"))
    output_tokens = _number(row.get("output_tokens"))
    total_tokens = row.get("total_tokens")
    if total_tokens is None and (input_tokens or output_tokens):
        total_tokens = input_tokens + output_tokens
    bucket["input_tokens"] += int(input_tokens)
    bucket["output_tokens"] += int(output_tokens)
    bucket["total_tokens"] += int(_number(total_tokens))
    bucket["cost_usd"] += _number(row.get("cost_usd"))
    bucket["usage_rows"] += 1


def compute_stats(
    logs_dir: Path,
    *,
    agent: str | None = None,
    since: datetime | str | None = None,
) -> dict[str, Any]:
    """Aggregate run and token spend stats by joining runs.jsonl and usage.jsonl."""
    since_dt = _coerce_since(since)
    runs = load_runs_ledger(logs_dir, agent=agent, since=since_dt)

    usage_rows = []
    for row in _iter_jsonl(Path(logs_dir) / USAGE_LEDGER_NAME):
        if agent is not None and str(row.get("agent")) != agent:
            continue
        if since_dt is not None:
            ts = parse_iso_utc(row.get("ts"))
            if ts is None or ts < since_dt:
                continue
        usage_rows.append(row)
    usage_by_log: dict[str, list[int]] = {}
    for index, row in enumerate(usage_rows):
        log = row.get("log")
        if isinstance(log, str) and log:
            usage_by_log.setdefault(log, []).append(index)
    matched_usage: set[int] = set()

    def take_usage(log_path: Any) -> dict[str, Any] | None:
        if not isinstance(log_path, str) or not log_path:
            return None
        indices = usage_by_log.get(log_path)
        if not indices:
            return None
        index = indices.pop()
        matched_usage.add(index)
        return usage_rows[index]

    totals = _empty_bucket()
    by_agent: dict[str, dict[str, Any]] = {}

    def bucket_for(name: str) -> dict[str, Any]:
        return by_agent.setdefault(name, _empty_bucket())

    for row in runs:
        agent_name = str(row.get("agent") or "unknown")
        agent_bucket = bucket_for(agent_name)
        status = str(row.get("status") or "")
        duration = _number(row.get("duration_seconds"))
        for bucket in (totals, agent_bucket):
            bucket["runs"] += 1
            if status in ("succeeded", "failed", "cancelled"):
                bucket[status] += 1
            bucket["duration_seconds"] += duration

        log_path = row.get("log_path")
        usage = row.get("usage")
        if isinstance(usage, dict):
            take_usage(log_path)
        else:
            usage = take_usage(log_path)
        if isinstance(usage, dict):
            _accumulate_usage(totals, usage)
            _accumulate_usage(agent_bucket, usage)

    for index, row in enumerate(usage_rows):
        if index in matched_usage:
            continue
        agent_name = str(row.get("agent") or "unknown")
        agent_bucket = bucket_for(agent_name)
        _accumulate_usage(totals, row)
        _accumulate_usage(agent_bucket, row)

    runs_total = int(totals["runs"])
    summary: dict[str, Any] = dict(totals)
    summary["runs_total"] = runs_total
    summary["runs_succeeded"] = int(totals["succeeded"])
    summary["runs_failed"] = int(totals["failed"])
    summary["runs_cancelled"] = int(totals["cancelled"])
    summary["success_rate"] = (
        round(int(totals["succeeded"]) / runs_total, 4) if runs_total else None
    )
    summary["average_duration_seconds"] = (
        round(float(totals["duration_seconds"]) / runs_total, 4) if runs_total else None
    )
    summary["by_agent"] = dict(sorted(by_agent.items()))
    # Drop duplicated counters that are exposed under clearer aliases.
    for key in ("succeeded", "failed", "cancelled"):
        summary.pop(key, None)
    return summary


def daemon_discovery_path(config_dir: Path) -> Path:
    return Path(config_dir).resolve() / DAEMON_DISCOVERY_NAME


def read_discovery(path: Path) -> dict[str, Any] | None:
    """Read daemon.json, returning None when missing or malformed."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def atomic_write_private_json(path: Path, payload: dict[str, Any]) -> None:
    """Atomically write owner-only JSON via a temp file + os.replace."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, separators=(",", ":"), default=str)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def write_discovery_file(
    config_dir: Path,
    *,
    host: str,
    port: int,
    token: str,
    repo_root: Path,
    logs_dir: Path,
    version: str,
    started_at: str | None = None,
    pid: int | None = None,
) -> Path:
    """Write `<config_dir>/daemon.json` atomically with 0600 permissions."""
    path = daemon_discovery_path(config_dir)
    payload = {
        "schema_version": SCHEMA_VERSION,
        "pid": pid if pid is not None else os.getpid(),
        "host": host,
        "port": int(port),
        "token": token,
        "repo_root": str(Path(repo_root).resolve()),
        "config_dir": str(Path(config_dir).resolve()),
        "logs_dir": str(Path(logs_dir).resolve()),
        "started_at": started_at or iso_utc(),
        "version": version,
    }
    atomic_write_private_json(path, payload)
    return path


def pid_is_alive(pid: int) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def remove_discovery_if_owned(path: Path, *, pid: int | None = None) -> bool:
    """Unlink daemon.json only when it still records this process."""
    data = read_discovery(path)
    if data is None:
        return False
    owner = pid if pid is not None else os.getpid()
    if data.get("pid") != owner:
        return False
    try:
        Path(path).unlink(missing_ok=True)
    except OSError:
        return False
    return True


def read_log_slice(path: Path, offset: int, limit: int = 65536) -> tuple[bytes, int]:
    """Read up to `limit` bytes starting at `offset`; returns (data, offset)."""
    try:
        with Path(path).open("rb") as fh:
            fh.seek(max(0, offset))
            return fh.read(max(0, limit)), max(0, offset)
    except OSError:
        return b"", max(0, offset)


def read_log_tail(path: Path, tail_lines: int = 200) -> tuple[str, int]:
    """Return the last `tail_lines` lines of a log plus the byte offset where they start."""
    path = Path(path)
    try:
        size = path.stat().st_size
    except OSError:
        return "", 0
    if size == 0:
        return "", 0
    if tail_lines <= 0:
        return "", size
    block = 65536
    data = b""
    offset = size
    with path.open("rb") as fh:
        while offset > 0 and data.count(b"\n") <= tail_lines:
            read_size = min(block, offset)
            offset -= read_size
            fh.seek(offset)
            data = fh.read(read_size) + data
    lines = data.splitlines(keepends=True)
    if len(lines) <= tail_lines:
        start_offset = size - len(data)
        selected = lines
    else:
        dropped = len(lines) - tail_lines
        selected = lines[dropped:]
        start_offset = size - len(data) + sum(len(line) for line in lines[:dropped])
    text = b"".join(selected).decode("utf-8", errors="replace")
    return text, start_offset


def active_path_set(paths: Iterable[Path] | None) -> set[Path]:
    active: set[Path] = set()
    for raw in paths or ():
        try:
            active.add(Path(raw).resolve())
        except OSError:
            continue
    return active
