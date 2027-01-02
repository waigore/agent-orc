from __future__ import annotations

import json
import os
import stat
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from agent_orc import messaging
from agent_orc.state import (
    DaemonState,
    RunRecord,
    SlotState,
    append_run_record,
    compute_stats,
    daemon_discovery_path,
    find_usage_for_log,
    iso_utc,
    load_runs_ledger,
    make_run_identity,
    parse_iso_utc,
    parse_since,
    pid_is_alive,
    read_discovery,
    read_log_slice,
    read_log_tail,
    remove_discovery_if_owned,
    run_matches,
    safe_agent_key,
    write_discovery_file,
)


def test_make_run_identity_sanitizes_agent_and_is_deterministic(tmp_path: Path) -> None:
    run_id, log_path = make_run_identity(
        tmp_path, "chain/step:1", 2, stamp="20260101T000000000000Z"
    )
    assert run_id == "chain-step-1-2-20260101T000000000000Z"
    assert log_path == (tmp_path / "chain-step-1" / "run-2-20260101T000000000000Z.log")
    assert log_path.parent.is_dir()
    assert safe_agent_key("a/b:c") == "a-b-c"


def test_parse_and_format_timestamps() -> None:
    now = datetime(2026, 1, 2, 12, 0, 0, tzinfo=UTC)
    assert parse_iso_utc("2026-01-02T12:00:00Z") == now
    assert parse_iso_utc("2026-01-02T12:00:00") == now
    assert parse_iso_utc("not-a-date") is None
    assert parse_iso_utc(None) is None
    assert iso_utc(now) == "2026-01-02T12:00:00.000000Z"
    assert iso_utc("2026-01-02T12:00:00Z") == "2026-01-02T12:00:00.000000Z"
    assert iso_utc("nonsense") == "nonsense"


def test_parse_since_relative_and_iso() -> None:
    now = datetime(2026, 1, 2, 12, 0, 0, tzinfo=UTC)
    assert parse_since("30m", now=now) == now - timedelta(minutes=30)
    assert parse_since("24h", now=now) == now - timedelta(hours=24)
    assert parse_since("7d", now=now) == now - timedelta(days=7)
    assert parse_since("45s", now=now) == now - timedelta(seconds=45)
    assert parse_since("2026-01-01T00:00:00Z") == datetime(2026, 1, 1, tzinfo=UTC)
    assert parse_since(None) is None
    assert parse_since("") is None
    with pytest.raises(ValueError):
        parse_since("yesterday")


def test_ledger_filters_sorting_and_corrupt_lines(tmp_path: Path) -> None:
    logs = tmp_path / "logs"
    logs.mkdir()
    rows = [
        RunRecord(
            run_id="a-1-t1",
            agent="agent-a",
            status="succeeded",
            started_at="2026-01-01T00:00:00.000000Z",
            issue="12",
        ).to_dict(),
        RunRecord(
            run_id="a-1-t2",
            agent="agent-a",
            status="failed",
            started_at="2026-01-02T00:00:00.000000Z",
            issue="13",
        ).to_dict(),
        RunRecord(
            run_id="b-1-t1",
            agent="agent-b",
            status="failed",
            started_at="2026-01-03T00:00:00.000000Z",
        ).to_dict(),
    ]
    for row in rows:
        append_run_record(logs, row)
    with (logs / "runs.jsonl").open("a", encoding="utf-8") as fh:
        fh.write("{broken json\n[]\n\n")

    all_rows = load_runs_ledger(logs)
    assert [row["run_id"] for row in all_rows] == ["b-1-t1", "a-1-t2", "a-1-t1"]
    assert len(load_runs_ledger(logs, agent="agent-a")) == 2
    assert [row["run_id"] for row in load_runs_ledger(logs, status="failed")] == [
        "b-1-t1",
        "a-1-t2",
    ]
    assert [row["run_id"] for row in load_runs_ledger(logs, issue="13")] == ["a-1-t2"]
    since = datetime(2026, 1, 2, tzinfo=UTC)
    assert [row["run_id"] for row in load_runs_ledger(logs, since=since)] == [
        "b-1-t1",
        "a-1-t2",
    ]
    assert load_runs_ledger(tmp_path / "missing") == []
    assert run_matches(rows[0], agent="agent-a", status="succeeded", issue="12", since=since) is (
        False
    )


def test_compute_stats_joins_runs_and_usage(tmp_path: Path) -> None:
    logs = tmp_path / "logs"
    logs.mkdir()
    run_ok = RunRecord(
        run_id="a-1-t1",
        agent="agent-a",
        status="succeeded",
        started_at="2026-01-01T00:00:00.000000Z",
        duration_seconds=10.0,
        log_path=str(logs / "agent-a" / "run-1-t1.log"),
    ).to_dict()
    # usage attached directly on the run record
    run_ok["usage"] = {
        "input_tokens": 100,
        "output_tokens": 50,
        "total_tokens": 150,
        "cost_usd": 0.01,
        "log": run_ok["log_path"],
    }
    run_no_usage = RunRecord(
        run_id="a-1-t2",
        agent="agent-a",
        status="failed",
        started_at="2026-01-01T01:00:00.000000Z",
        duration_seconds=5.0,
        log_path=str(logs / "agent-a" / "run-1-t2.log"),
    ).to_dict()
    run_cancel = RunRecord(
        run_id="b-1-t1",
        agent="agent-b",
        status="cancelled",
        started_at="2026-01-01T02:00:00.000000Z",
        duration_seconds=1.0,
    ).to_dict()
    for row in (run_ok, run_no_usage, run_cancel):
        append_run_record(logs, row)
    usage_rows = [
        {
            "ts": "2026-01-01T00:00:05.000000Z",
            "agent": "agent-a",
            "log": run_ok["log_path"],
            "input_tokens": 100,
            "output_tokens": 50,
            "total_tokens": 150,
            "cost_usd": 0.01,
        },
        {
            "ts": "2026-01-01T01:00:05.000000Z",
            "agent": "agent-a",
            "log": run_no_usage["log_path"],
            "input_tokens": 10,
            "output_tokens": 5,
            "cost_usd": 0.02,
        },
        {
            "ts": "2026-01-01T03:00:00.000000Z",
            "agent": "agent-b",
            "log": "/unmatched.log",
            "input_tokens": 7,
            "total_tokens": 7,
        },
    ]
    usage_path = logs / "usage.jsonl"
    usage_path.write_text(
        "\n".join(json.dumps(row) for row in usage_rows) + "\nnot-json\n",
        encoding="utf-8",
    )

    stats = compute_stats(logs)
    assert stats["runs_total"] == 3
    assert stats["runs_succeeded"] == 1
    assert stats["runs_failed"] == 1
    assert stats["runs_cancelled"] == 1
    assert stats["duration_seconds"] == pytest.approx(16.0)
    assert stats["success_rate"] == pytest.approx(0.3333)
    assert stats["average_duration_seconds"] == pytest.approx(16.0 / 3, rel=1e-3)
    assert stats["input_tokens"] == 117
    assert stats["output_tokens"] == 55
    assert stats["total_tokens"] == 172
    assert stats["cost_usd"] == pytest.approx(0.03)
    assert stats["usage_rows"] == 3
    agents = stats["by_agent"]
    assert agents["agent-a"]["runs"] == 2
    assert agents["agent-a"]["total_tokens"] == 165
    assert agents["agent-b"]["runs"] == 1
    assert agents["agent-b"]["total_tokens"] == 7

    filtered = compute_stats(logs, agent="agent-a")
    assert filtered["runs_total"] == 2
    assert filtered["total_tokens"] == 165

    empty = compute_stats(tmp_path / "nope")
    assert empty["runs_total"] == 0
    assert empty["success_rate"] is None
    assert empty["average_duration_seconds"] is None

    found = find_usage_for_log(logs, run_no_usage["log_path"])
    assert found is not None and found["input_tokens"] == 10
    assert find_usage_for_log(logs, "") is None
    assert find_usage_for_log(logs, "/missing.log") is None


def test_daemon_state_tracks_slots_runs_and_events(tmp_path: Path) -> None:
    messaging.clear_subscribers()
    events: list[tuple[str, object]] = []
    for topic in ("slot.state", "run.start", "run.end"):
        messaging.subscribe(topic, lambda payload, t=topic: events.append((t, payload)))
    logs = tmp_path / "logs"
    state = DaemonState(recent_limit=1)
    slot = SlotState(slot_id="agent#1", agent="agent", parallel_id=1)
    state.register_slot(slot)
    record = RunRecord(run_id="agent-1-t1", agent="agent", log_path=str(logs / "a.log"))
    record.workdir = str(tmp_path / "wt")
    state.start_run(record)
    assert state.active_log_paths() == {(logs / "a.log").resolve()}
    assert state.active_worktree_paths() == {(tmp_path / "wt").resolve()}
    assert "agent-1-t1" in state.active_runs
    state.finish_run(record, logs)
    assert state.active_runs == {}
    assert record.finished_at is not None
    assert record.duration_seconds is not None
    assert quote_ledger(logs) == ["agent-1-t1"]

    record2 = RunRecord(run_id="agent-1-t2", agent="agent")
    state.finish_run(record2, logs)
    assert len(state.recent_runs) == 1
    state.remove_slot("agent#1")
    assert "agent#1" not in state.slots
    topics = [topic for topic, _payload in events]
    assert topics == ["slot.state", "run.start", "run.end", "run.end", "slot.state"]
    messaging.clear_subscribers()


def quote_ledger(logs: Path) -> list[str]:
    data = (logs / "runs.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line)["run_id"] for line in data]


def test_discovery_file_permissions_ownership_and_removal(tmp_path: Path) -> None:
    config_dir = tmp_path / ".orc"
    config_dir.mkdir()
    path = write_discovery_file(
        config_dir,
        host="127.0.0.1",
        port=12345,
        token="secret-token",
        repo_root=tmp_path,
        logs_dir=tmp_path / "logs",
        version="0.1.0",
        started_at="2026-01-02T00:00:00.000000Z",
        pid=4242,
    )
    assert path == daemon_discovery_path(config_dir)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    data = read_discovery(path)
    assert data is not None
    assert data["schema_version"] == 1
    assert data["pid"] == 4242
    assert data["token"] == "secret-token"
    assert data["repo_root"] == str(tmp_path.resolve())
    assert data["started_at"] == "2026-01-02T00:00:00.000000Z"
    assert os.listdir(config_dir) == ["daemon.json"]

    assert remove_discovery_if_owned(path, pid=os.getpid()) is False
    assert path.exists()
    assert remove_discovery_if_owned(path, pid=4242) is True
    assert not path.exists()
    assert remove_discovery_if_owned(path, pid=4242) is False

    path.write_text("{bad", encoding="utf-8")
    assert read_discovery(path) is None
    assert remove_discovery_if_owned(path, pid=os.getpid()) is False


def test_pid_is_alive_handles_bad_and_current_pid() -> None:
    assert pid_is_alive(os.getpid()) is True
    assert pid_is_alive(0) is False
    assert pid_is_alive(-4) is False
    assert isinstance(pid_is_alive(9999999), bool)


def test_log_slice_tail_and_follow_helpers(tmp_path: Path) -> None:
    log = tmp_path / "run.log"
    log.write_bytes(b"one\ntwo\nthree\nfour\n")
    text, offset = read_log_tail(log, 2)
    assert text == "three\nfour\n"
    assert offset == len("one\ntwo\n")
    assert read_log_tail(log, 0) == ("", log.stat().st_size)
    assert read_log_tail(log, 99) == (log.read_text(encoding="utf-8"), 0)
    assert read_log_tail(tmp_path / "missing.log") == ("", 0)

    data, offset = read_log_slice(log, 4, 3)
    assert data == b"two"
    assert offset == 4
    data, offset = read_log_slice(tmp_path / "missing.log", 0, 10)
    assert data == b"" and offset == 0

    empty = tmp_path / "empty.log"
    empty.write_bytes(b"")
    assert read_log_tail(empty, 5) == ("", 0)
    # More than one block of content only reads the needed tail.
    big = tmp_path / "big.log"
    big.write_bytes(b"".join(f"line-{i}\n".encode() for i in range(20000)))
    tail_text, tail_offset = read_log_tail(big, 3)
    assert tail_text == "line-19997\nline-19998\nline-19999\n"
    assert tail_offset == big.stat().st_size - len(tail_text)


@pytest.mark.asyncio
async def test_async_publish_wraps_and_filters() -> None:
    messaging.clear_subscribers()
    async with messaging.subscribe_async(["a"]) as sub:
        messaging.publish("b", {"ignored": True})
        messaging.publish("a", {"x": 1})
        event = await sub.queue.get()
        assert event["topic"] == "a"
        assert event["payload"] == {"x": 1}
        assert isinstance(event["seq"], int)
        assert event["ts"].endswith("Z")
        assert len(sub) == 0


@pytest.mark.asyncio
async def test_async_publish_drops_oldest_when_queue_full() -> None:
    messaging.clear_subscribers()
    async with messaging.subscribe_async(maxsize=1) as sub:
        messaging.publish("t", 1)
        messaging.publish("t", 2)
        await asyncio_sleep()
        event = await sub.queue.get()
        assert event["payload"] == 2
        assert sub.queue.empty()


async def asyncio_sleep() -> None:
    import asyncio

    await asyncio.sleep(0.01)


@pytest.mark.asyncio
async def test_async_publish_from_worker_thread() -> None:
    messaging.clear_subscribers()
    async with messaging.subscribe_async() as sub:
        thread = threading.Thread(target=lambda: messaging.publish("t", "from-thread"))
        thread.start()
        thread.join()
        event = await sub.queue.get()
        assert event["payload"] == "from-thread"
    # Subscription removed after context exit.
    messaging.publish("t", "after")
    assert sub.queue.empty()
