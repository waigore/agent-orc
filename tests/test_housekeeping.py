from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

from agent_orc.housekeeping import run_housekeeping


def _write(path: Path, text: str, *, mtime: datetime | None = None) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if mtime is not None:
        os.utime(path, (mtime.timestamp(), mtime.timestamp()))
    return path


def test_housekeeping_removes_expired_and_skips_active(tmp_path: Path) -> None:
    now = datetime(2026, 1, 10, 12, 0, tzinfo=UTC)
    old = now - timedelta(days=6)
    fresh = now - timedelta(days=1)
    logs = tmp_path / "logs"
    gone_log = _write(logs / "agent" / "run-1-old.log", "old\n", mtime=old)
    _write(str(gone_log) + ".hermes-usage.json", "{}", mtime=old)
    kept_log = _write(logs / "agent" / "run-1-new.log", "new\n", mtime=fresh)
    active_log = _write(logs / "agent" / "run-1-active.log", "active\n", mtime=old)
    _write(str(active_log) + ".hermes-usage.json", "{}", mtime=old)
    backup = _write(logs / "orchestrator.log.2026-01-01", "rotated\n", mtime=old)
    _write(logs / "orchestrator.log.2026-01-09", "rotated\n", mtime=fresh)
    orchestrator = _write(logs / "orchestrator.log", "main\n", mtime=old)
    usage = _write(
        logs / "usage.jsonl",
        json.dumps({"ts": "2025-01-01T00:00:00Z", "total_tokens": 5}) + "\n",
        mtime=old,
    )
    ledger = logs / "runs.jsonl"
    ledger.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "run_id": "old-run",
                        "started_at": (old - timedelta(days=1)).isoformat(),
                    }
                ),
                json.dumps(
                    {
                        "run_id": "new-run",
                        "started_at": fresh.isoformat(),
                    }
                ),
                json.dumps(
                    {
                        "run_id": "active-run",
                        "started_at": old.isoformat(),
                    }
                ),
                json.dumps({"run_id": "no-ts"}),
                "{corrupt",
                "[]",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    report = run_housekeeping(
        logs,
        retention_days=5,
        active_log_paths=[active_log],
        active_run_ids=["active-run"],
        now=now,
    )
    assert report.retention_days == 5
    assert report.ran_at == "2026-01-10T12:00:00.000000Z"
    assert report.removed_logs == 1
    assert report.removed_sidecars == 1
    assert report.removed_orchestrator_backups == 1
    assert report.compacted_runs == 4
    assert report.skipped_active == 2  # active log + its sidecar
    assert not gone_log.exists()
    assert not Path(str(gone_log) + ".hermes-usage.json").exists()
    assert kept_log.exists()
    assert active_log.exists()
    assert Path(str(active_log) + ".hermes-usage.json").exists()
    assert not backup.exists()
    assert orchestrator.exists()
    assert usage.exists()
    assert "5" in usage.read_text(encoding="utf-8")
    kept_rows = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines()]
    assert [row["run_id"] for row in kept_rows] == ["new-run", "active-run"]
    assert report.to_dict()["removed_logs"] == 1


def test_housekeeping_zero_retention_noop(tmp_path: Path) -> None:
    old = datetime(2020, 1, 1, tzinfo=UTC)
    logs = tmp_path / "logs"
    old_log = _write(logs / "a" / "run-1-old.log", "x", mtime=old)
    ledger = _write(logs / "runs.jsonl", json.dumps({"run_id": "x"}) + "\n", mtime=old)
    report = run_housekeeping(logs, retention_days=0, now=datetime.now(UTC))
    assert report.removed_logs == 0
    assert report.compacted_runs == 0
    assert old_log.exists()
    assert ledger.exists()


def test_housekeeping_missing_dir_and_no_changes(tmp_path: Path) -> None:
    report = run_housekeeping(tmp_path / "missing", retention_days=5)
    assert report.removed_logs == 0
    assert report.compacted_runs == 0

    logs = tmp_path / "logs"
    now = datetime(2026, 1, 10, tzinfo=UTC)
    ledger = _write(
        logs / "runs.jsonl",
        json.dumps({"run_id": "new", "started_at": now.isoformat()}) + "\n",
    )
    before = ledger.read_text(encoding="utf-8")
    report = run_housekeeping(logs, retention_days=5, now=now)
    assert report.compacted_runs == 0
    assert ledger.read_text(encoding="utf-8") == before
