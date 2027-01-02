"""Log rotation cleanup, run ledger compaction, and retained usage ledger."""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from agent_orc.state import (
    RUNS_LEDGER_NAME,
    USAGE_LEDGER_NAME,
    active_path_set,
    iso_utc,
    parse_iso_utc,
    runs_ledger_path,
    utc_now,
)

logger = logging.getLogger("agent_orc.housekeeping")

HERMES_SIDECAR_SUFFIX = ".hermes-usage.json"


@dataclass
class HousekeepingReport:
    """Counts removed by one housekeeping pass."""

    retention_days: int
    ran_at: str
    removed_logs: int = 0
    removed_sidecars: int = 0
    removed_orchestrator_backups: int = 0
    compacted_runs: int = 0
    skipped_active: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _mtime(path: Path) -> datetime | None:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)
    except OSError:
        return None


def _is_active(path: Path, active: set[Path]) -> bool:
    try:
        resolved = path.resolve()
    except OSError:
        resolved = path
    if resolved in active:
        return True
    name = path.name
    if name.endswith(HERMES_SIDECAR_SUFFIX):
        base = path.with_name(name[: -len(HERMES_SIDECAR_SUFFIX)])
        try:
            if base.resolve() in active:
                return True
        except OSError:
            return False
    return False


def _compact_runs(path: Path, cutoff: datetime, active_run_ids: set[str]) -> int:
    if not path.is_file():
        return 0
    kept: list[str] = []
    removed = 0
    try:
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                text = line.strip()
                if not text:
                    continue
                try:
                    obj = json.loads(text)
                except json.JSONDecodeError:
                    removed += 1
                    continue
                if not isinstance(obj, dict):
                    removed += 1
                    continue
                run_id = str(obj.get("run_id") or "")
                ts = parse_iso_utc(obj.get("finished_at") or obj.get("started_at"))
                if run_id and run_id in active_run_ids:
                    kept.append(json.dumps(obj, ensure_ascii=False, separators=(",", ":")))
                elif ts is not None and ts >= cutoff:
                    kept.append(json.dumps(obj, ensure_ascii=False, separators=(",", ":")))
                else:
                    removed += 1
    except OSError:
        return 0
    if removed == 0:
        return 0
    tmp = path.parent / f".{path.name}.{os.getpid()}.tmp"
    try:
        tmp.write_text("".join(line + "\n" for line in kept), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return 0
    return removed


def run_housekeeping(
    logs_dir: Path,
    *,
    retention_days: int,
    active_log_paths: Iterable[Path] | None = None,
    active_run_ids: Iterable[str] | None = None,
    now: datetime | None = None,
) -> HousekeepingReport:
    """Delete expired run logs/sidecars/backups and compact runs.jsonl.

    Never deletes logs belonging to active runs, never modifies usage.jsonl, and
    does nothing when retention_days <= 0.
    """
    logs_dir = Path(logs_dir)
    ref_now = now or utc_now()
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=UTC)
    report = HousekeepingReport(retention_days=retention_days, ran_at=iso_utc(ref_now))
    if retention_days <= 0:
        return report

    cutoff = ref_now - timedelta(days=retention_days)
    active = active_path_set(active_log_paths)
    active_ids = {str(run_id) for run_id in (active_run_ids or ())}

    if logs_dir.is_dir():
        for path in sorted(logs_dir.rglob("*")):
            if not path.is_file():
                continue
            name = path.name
            if name in {USAGE_LEDGER_NAME, RUNS_LEDGER_NAME} or name == "orchestrator.log":
                continue
            if name.startswith("orchestrator.log."):
                if _is_active(path, active):
                    report.skipped_active += 1
                    continue
                modified = _mtime(path)
                if modified is not None and modified < cutoff:
                    try:
                        path.unlink(missing_ok=True)
                        report.removed_orchestrator_backups += 1
                    except OSError:
                        logger.warning("failed to remove rotated log %s", path)
                continue
            if name.endswith(HERMES_SIDECAR_SUFFIX) and "run-" in name:
                if _is_active(path, active):
                    report.skipped_active += 1
                    continue
                modified = _mtime(path)
                if modified is not None and modified < cutoff:
                    try:
                        path.unlink(missing_ok=True)
                        report.removed_sidecars += 1
                    except OSError:
                        logger.warning("failed to remove sidecar %s", path)
                continue
            if name.startswith("run-") and name.endswith(".log"):
                if _is_active(path, active):
                    report.skipped_active += 1
                    continue
                modified = _mtime(path)
                if modified is not None and modified < cutoff:
                    try:
                        path.unlink(missing_ok=True)
                        report.removed_logs += 1
                    except OSError:
                        logger.warning("failed to remove run log %s", path)

    report.compacted_runs = _compact_runs(runs_ledger_path(logs_dir), cutoff, active_ids)
    return report
