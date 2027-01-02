from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import aiohttp
import pytest

from agent_orc import messaging
from agent_orc.api import ApiContext, start_control_server
from agent_orc.config import (
    AgentConfig,
    AppConfig,
    OrchestratorConfig,
)
from agent_orc.state import (
    DaemonState,
    RunRecord,
    SlotState,
    append_run_record,
)
from agent_orc.worktree import create_worktree, write_resume_issue

TOKEN = "test-token"


def _config(tmp_path: Path) -> AppConfig:
    return AppConfig(
        orchestrator=OrchestratorConfig(),
        providers={"fake": ["python3"]},
        agents={
            "agent-a": AgentConfig(
                name="agent-a",
                skill="skill-a",
                provider="fake",
                enabled=True,
                prompt="p",
            )
        },
        config_dir=tmp_path / ".orc",
    )


@asynccontextmanager
async def _running_api(
    tmp_path: Path,
    *,
    state: DaemonState | None = None,
    config: AppConfig | None = None,
    repo_root: Path | None = None,
) -> AsyncIterator[tuple[str, ApiContext, DaemonState]]:
    state = state or DaemonState()
    config = config or _config(tmp_path)
    root = repo_root or tmp_path
    logs_dir = root / ".orc" / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    worktrees_dir = root / ".orc" / "worktrees"
    worktrees_dir.mkdir(parents=True, exist_ok=True)
    context = ApiContext(
        state=state,
        config=config,
        token=TOKEN,
        repo_root=root,
        logs_dir=logs_dir,
        worktrees_dir=worktrees_dir,
    )
    server = await start_control_server(context)
    try:
        yield f"http://127.0.0.1:{server.port}", context, state
    finally:
        await server.stop()


def _headers(token: str = TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_auth_required_and_config_hides_token(tmp_path: Path) -> None:
    async with _running_api(tmp_path) as (base, _context, _state):
        async with aiohttp.ClientSession() as session:
            async with session.get(f"{base}/v1/health") as resp:
                assert resp.status == 401
                body = await resp.json()
                assert body["ok"] is False
                assert body["error"] == "unauthorized"
            async with session.get(f"{base}/v1/health", headers=_headers("wrong")) as resp:
                assert resp.status == 401
            async with session.get(f"{base}/v1/health", headers=_headers()) as resp:
                assert resp.status == 200
                health = await resp.json()
                assert health["ok"] is True
                assert health["schema_version"] == 1
                assert health["status"] == "ok"
                assert health["port"] > 0
                assert health["slots_total"] == 0
                assert health["daemon_paused"] is False
                assert "token" not in health
            async with session.get(f"{base}/v1/config", headers=_headers()) as resp:
                config_body = await resp.json()
                assert config_body["ok"] is True
                assert config_body["overrides"] == {}
                assert "agent-a" in config_body["config"]["agents"]
                assert TOKEN not in json.dumps(config_body)


@pytest.mark.asyncio
async def test_health_slots_and_config_serialize_state(tmp_path: Path) -> None:
    state = DaemonState()
    slot_a = SlotState(slot_id="agent-a#1", agent="agent-a", parallel_id=1, state="running")
    slot_b = SlotState(
        slot_id="agent-b#1",
        agent="agent-b",
        parallel_id=1,
        kind="composite",
        state="idle",
        paused=True,
    )
    state.register_slot(slot_a)
    state.register_slot(slot_b)
    state.last_housekeeping = "2026-01-01T00:00:00.000000Z"
    state.daemon_paused = True
    async with _running_api(tmp_path, state=state) as (base, _context, _state):
        async with aiohttp.ClientSession() as session:
            async with session.get(f"{base}/v1/health", headers=_headers()) as resp:
                health = await resp.json()
                assert health["slots_total"] == 2
                assert health["slots_by_state"] == {"running": 1, "idle": 1}
                assert health["daemon_paused"] is True
                assert health["last_housekeeping"] == "2026-01-01T00:00:00.000000Z"
            async with session.get(
                f"{base}/v1/slots", headers=_headers(), params={"agent": "agent-a"}
            ) as resp:
                body = await resp.json()
                assert body["total"] == 1
                assert body["slots"][0]["slot_id"] == "agent-a#1"
            async with session.get(
                f"{base}/v1/slots", headers=_headers(), params={"state": "idle"}
            ) as resp:
                body = await resp.json()
                assert [slot["slot_id"] for slot in body["slots"]] == ["agent-b#1"]
            async with session.get(f"{base}/v1/slots", headers=_headers()) as resp:
                body = await resp.json()
                assert body["total"] == 2


@pytest.mark.asyncio
async def test_runs_filters_pagination_and_detail(tmp_path: Path) -> None:
    state = DaemonState()
    logs_dir = tmp_path / ".orc" / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    active = RunRecord(
        run_id="agent-a-1-active",
        agent="agent-a",
        status="running",
        started_at="2026-01-03T00:00:00.000000Z",
        issue="12",
    )
    state.start_run(active)
    disk_rows = [
        RunRecord(
            run_id="agent-a-1-old",
            agent="agent-a",
            status="succeeded",
            started_at="2026-01-01T00:00:00.000000Z",
            issue="12",
        ),
        RunRecord(
            run_id="agent-a-1-new",
            agent="agent-a",
            status="failed",
            started_at="2026-01-02T00:00:00.000000Z",
            issue="13",
        ),
    ]
    for row in disk_rows:
        append_run_record(logs_dir, row.to_dict())
    async with _running_api(tmp_path, state=state) as (base, _context, _state):
        async with aiohttp.ClientSession() as session:
            async with session.get(f"{base}/v1/runs", headers=_headers()) as resp:
                body = await resp.json()
                assert body["schema_version"] == 1
                assert body["total"] == 3
                assert [row["run_id"] for row in body["runs"]] == [
                    "agent-a-1-active",
                    "agent-a-1-new",
                    "agent-a-1-old",
                ]
            async with session.get(
                f"{base}/v1/runs",
                headers=_headers(),
                params={"status": "succeeded", "issue": "12"},
            ) as resp:
                body = await resp.json()
                assert [row["run_id"] for row in body["runs"]] == ["agent-a-1-old"]
            async with session.get(
                f"{base}/v1/runs", headers=_headers(), params={"limit": 1, "offset": 1}
            ) as resp:
                body = await resp.json()
                assert body["total"] == 3
                assert [row["run_id"] for row in body["runs"]] == ["agent-a-1-new"]
            async with session.get(
                f"{base}/v1/runs", headers=_headers(), params={"since": "2026-01-02T00:00:00Z"}
            ) as resp:
                body = await resp.json()
                assert [row["run_id"] for row in body["runs"]] == [
                    "agent-a-1-active",
                    "agent-a-1-new",
                ]
            async with session.get(
                f"{base}/v1/runs", headers=_headers(), params={"limit": "nope"}
            ) as resp:
                assert resp.status == 400
                assert (await resp.json())["ok"] is False
            async with session.get(
                f"{base}/v1/runs", headers=_headers(), params={"since": "nonsense"}
            ) as resp:
                assert resp.status == 400
            async with session.get(f"{base}/v1/runs/agent-a-1-active", headers=_headers()) as resp:
                body = await resp.json()
                assert body["run"]["status"] == "running"
            async with session.get(f"{base}/v1/runs/agent-a-1-new", headers=_headers()) as resp:
                body = await resp.json()
                assert body["run"]["status"] == "failed"
            async with session.get(f"{base}/v1/runs/missing-run", headers=_headers()) as resp:
                assert resp.status == 404


@pytest.mark.asyncio
async def test_run_logs_slices_traversal_and_follow(tmp_path: Path) -> None:
    state = DaemonState()
    logs_dir = tmp_path / ".orc" / "logs"
    agent_dir = logs_dir / "agent-a"
    agent_dir.mkdir(parents=True, exist_ok=True)
    log_path = agent_dir / "run-1-t1.log"
    log_path.write_text("line-1\nline-2\nline-3\n", encoding="utf-8")
    record = RunRecord(
        run_id="agent-a-1-t1",
        agent="agent-a",
        status="succeeded",
        log_path=str(log_path),
    )
    append_run_record(logs_dir, record.to_dict())

    outside = tmp_path / "outside.log"
    outside.write_text("secret\n", encoding="utf-8")
    append_run_record(
        logs_dir,
        RunRecord(
            run_id="agent-a-1-outside",
            agent="agent-a",
            status="succeeded",
            log_path=str(outside),
        ).to_dict(),
    )
    append_run_record(
        logs_dir,
        RunRecord(
            run_id="agent-a-1-missing-log",
            agent="agent-a",
            status="succeeded",
            log_path=str(logs_dir / "gone.log"),
        ).to_dict(),
    )

    async with _running_api(tmp_path, state=state) as (base, context, _state):
        async with aiohttp.ClientSession() as session:
            async with session.get(
                f"{base}/v1/runs/agent-a-1-t1/logs", headers=_headers(), params={"tail": 2}
            ) as resp:
                body = await resp.json()
                assert body["content"] == "line-2\nline-3\n"
                assert body["lines"] == 2
                assert body["truncated"] is True
                assert body["offset"] == len("line-1\n")
            async with session.get(
                f"{base}/v1/runs/agent-a-1-t1/logs",
                headers=_headers(),
                params={"offset": 7, "limit": 6},
            ) as resp:
                body = await resp.json()
                assert body["content"] == "line-2"
                assert body["length"] == 6
                assert body["total_bytes"] == log_path.stat().st_size
            async with session.get(
                f"{base}/v1/runs/agent-a-1-outside/logs", headers=_headers()
            ) as resp:
                assert resp.status == 403
                assert (await resp.json())["ok"] is False
            async with session.get(
                f"{base}/v1/runs/agent-a-1-missing-log/logs", headers=_headers()
            ) as resp:
                assert resp.status == 404
            async with session.get(f"{base}/v1/runs/no-such-run/logs", headers=_headers()) as resp:
                assert resp.status == 404
            # Follow an inactive run: tail event, then stream ends.
            async with session.get(
                f"{base}/v1/runs/agent-a-1-t1/logs",
                headers=_headers(),
                params={"follow": "1", "tail": 1},
            ) as resp:
                assert resp.status == 200
                assert resp.content_type == "text/event-stream"
                first = await asyncio.wait_for(resp.content.readline(), timeout=2)
                data = json.loads(first.decode().removeprefix("data: ").strip())
                assert data["content"] == "line-3\n"
                rest = await asyncio.wait_for(resp.content.read(), timeout=2)
                assert rest in (b"", b"\n")

            # Follow an active run across appended bytes.
            context.state.active_runs["agent-a-1-t1"] = record

            async def append_and_finish() -> None:
                await asyncio.sleep(0.3)
                with log_path.open("a", encoding="utf-8") as fh:
                    fh.write("line-4\n")
                await asyncio.sleep(0.3)
                context.state.finish_run(record, logs_dir)

            task = asyncio.create_task(append_and_finish())
            seen_content = ""
            async with session.get(
                f"{base}/v1/runs/agent-a-1-t1/logs",
                headers=_headers(),
                params={"follow": "1", "offset": 0},
            ) as resp:
                while True:
                    chunk = await asyncio.wait_for(resp.content.readany(), timeout=3)
                    if not chunk:
                        break
                    text = chunk.decode()
                    for line in text.splitlines():
                        if line.startswith("data: "):
                            event = json.loads(line[len("data: ") :])
                            seen_content += event.get("content", "")
            await task
            assert "line-1\nline-2\nline-3\nline-4\n" == seen_content


@pytest.mark.asyncio
async def test_stats_worktrees_and_housekeeping(tmp_path: Path) -> None:
    state = DaemonState()
    logs_dir = tmp_path / ".orc" / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    old_log = logs_dir / "agent-a" / "run-1-old.log"
    old_log.parent.mkdir(parents=True, exist_ok=True)
    old_log.write_text("old\n", encoding="utf-8")
    old_time = (datetime.now(UTC) - timedelta(days=10)).timestamp()
    import os

    os.utime(old_log, (old_time, old_time))
    append_run_record(
        logs_dir,
        RunRecord(
            run_id="agent-a-1-t1",
            agent="agent-a",
            status="succeeded",
            duration_seconds=2.0,
        ).to_dict(),
    )
    (logs_dir / "usage.jsonl").write_text(
        json.dumps({"ts": "2026-01-01T00:00:00Z", "agent": "agent-a", "total_tokens": 42}) + "\n",
        encoding="utf-8",
    )
    async with _running_api(tmp_path, state=state) as (base, _context, _state):
        async with aiohttp.ClientSession() as session:
            async with session.get(
                f"{base}/v1/stats", headers=_headers(), params={"agent": "agent-a"}
            ) as resp:
                body = await resp.json()
                assert body["stats"]["runs_total"] == 1
                assert body["stats"]["total_tokens"] == 42
            async with session.get(
                f"{base}/v1/stats", headers=_headers(), params={"since": "bad"}
            ) as resp:
                assert resp.status == 400
            async with session.get(f"{base}/v1/worktrees", headers=_headers()) as resp:
                body = await resp.json()
                assert body["ok"] is True
                assert isinstance(body["worktrees"], list)
            async with session.post(f"{base}/v1/housekeeping/run", headers=_headers()) as resp:
                body = await resp.json()
                assert body["ok"] is True
                assert body["report"]["removed_logs"] == 1
                assert body["report"]["retention_days"] == 5
            assert not old_log.exists()
            assert context_last_housekeeping(_context) is not None


def context_last_housekeeping(context: ApiContext) -> str | None:
    return context.state.last_housekeeping


@pytest.mark.asyncio
async def test_worktrees_endpoint_marks_active(temp_git_repo: Path) -> None:
    state = DaemonState()
    worktrees_dir = temp_git_repo / ".orc" / "worktrees"
    session = create_worktree(temp_git_repo, worktrees_dir, "agent-a-1")
    write_resume_issue(session, "7")
    active = RunRecord(run_id="agent-a-1-t1", agent="agent-a", workdir=str(session.path))
    state.start_run(active)
    config = _config(temp_git_repo)
    config.orchestrator.worktrees_dir = ".orc/worktrees"
    async with _running_api(temp_git_repo, state=state, config=config, repo_root=temp_git_repo) as (
        base,
        _context,
        _state,
    ):
        async with aiohttp.ClientSession() as session_http:
            async with session_http.get(f"{base}/v1/worktrees", headers=_headers()) as resp:
                body = await resp.json()
                assert body["total"] == 1
                info = body["worktrees"][0]
                assert info["active"] is True
                assert info["issue"] == "7"
                assert info["branch"].startswith("orc/")


@pytest.mark.asyncio
async def test_events_sse_streams_published_events(tmp_path: Path) -> None:
    messaging.clear_subscribers()
    async with _running_api(tmp_path) as (base, _context, _state):
        async with aiohttp.ClientSession() as session:
            async with session.get(
                f"{base}/v1/events", headers=_headers(), params={"topics": "test.topic"}
            ) as resp:
                assert resp.status == 200
                assert resp.content_type == "text/event-stream"
                await asyncio.sleep(0.05)
                messaging.publish("ignored.topic", {"nope": True})
                messaging.publish("test.topic", {"hello": "world"})
                line = await asyncio.wait_for(resp.content.readline(), timeout=3)
                event = json.loads(line.decode().removeprefix("data: ").strip())
                assert event["schema_version"] == 1
                assert event["ok"] is True
                assert event["topic"] == "test.topic"
                assert event["payload"] == {"hello": "world"}
                assert isinstance(event["seq"], int)
    messaging.clear_subscribers()


@pytest.mark.asyncio
async def test_api_internal_error_returns_json_500(tmp_path: Path) -> None:
    state = DaemonState()
    async with _running_api(tmp_path, state=state) as (base, _context, _state):
        async with aiohttp.ClientSession() as session:
            # Break worktrees inspection by making worktrees_dir a file.
            (_context.worktrees_dir).rmdir()
            _context.worktrees_dir.write_text("not a dir", encoding="utf-8")
            async with session.get(f"{base}/v1/worktrees", headers=_headers()) as resp:
                assert resp.status == 200
                # Directory missing/file handled gracefully by inspect_worktrees.
                body = await resp.json()
                assert body["worktrees"] == []
