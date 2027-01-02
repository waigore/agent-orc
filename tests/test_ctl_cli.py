from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from agent_orc import ctl_cli, messaging
from agent_orc.api import ApiContext, start_control_server
from agent_orc.config import AgentConfig, AppConfig, OrchestratorConfig
from agent_orc.state import (
    DaemonState,
    RunRecord,
    SlotState,
    append_run_record,
    write_discovery_file,
)
from agent_orc.worktree import create_worktree, write_resume_issue
from helpers import write_test_config

TOKEN = "ctl-token"


def _make_config(tmp_path: Path) -> AppConfig:
    config = AppConfig(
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
    return config


class ThreadedApi:
    def __init__(self, context: ApiContext) -> None:
        self.context = context
        self._loop = asyncio.new_event_loop()
        self._ready = threading.Event()
        self._stop_event: asyncio.Event | None = None
        self._server = None
        self.port = 0
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._main())
        finally:
            self._loop.close()

    async def _main(self) -> None:
        self._server = await start_control_server(self.context)
        self.port = self._server.port
        self._stop_event = asyncio.Event()
        self._ready.set()
        await self._stop_event.wait()
        await self._server.stop()

    def start(self) -> ThreadedApi:
        self._thread.start()
        assert self._ready.wait(timeout=5), "control server did not start"
        return self

    def stop(self) -> None:
        if self._stop_event is not None:
            self._loop.call_soon_threadsafe(self._stop_event.set)
        self._thread.join(timeout=5)


def _start_threaded(
    tmp_path: Path, state: DaemonState, *, write_discovery: bool = True
) -> ThreadedApi:
    config = _make_config(tmp_path)
    context = ApiContext(
        state=state,
        config=config,
        token=TOKEN,
        repo_root=tmp_path,
        logs_dir=tmp_path / ".orc" / "logs",
        worktrees_dir=tmp_path / ".orc" / "worktrees",
    )
    (tmp_path / ".orc" / "logs").mkdir(parents=True, exist_ok=True)
    (tmp_path / ".orc" / "worktrees").mkdir(parents=True, exist_ok=True)
    api = ThreadedApi(context).start()
    if write_discovery:
        write_discovery_file(
            tmp_path / ".orc",
            host="127.0.0.1",
            port=api.port,
            token=TOKEN,
            repo_root=tmp_path,
            logs_dir=tmp_path / ".orc" / "logs",
            version="0.1.0",
            pid=os.getpid(),
        )
    return api


def _run_cli(capsys: pytest.CaptureFixture[str], argv: list[str]) -> tuple[int, str, str]:
    code = ctl_cli.main(argv)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _seed_offline(
    tmp_path: Path, fake_cli: Path, *, run_log: str = "line-1\nline-2\nline-3\n"
) -> tuple[Path, Path, str]:
    cfg_dir = tmp_path / ".orc"
    write_test_config(cfg_dir, fake_cli=fake_cli, agents=["agent-a"], cooldown=0, stagger=0)
    logs_dir = tmp_path / ".orc" / "logs"
    agent_dir = logs_dir / "agent-a"
    agent_dir.mkdir(parents=True, exist_ok=True)
    log_path = agent_dir / "run-1-t1.log"
    log_path.write_text(run_log, encoding="utf-8")
    append_run_record(
        logs_dir,
        RunRecord(
            run_id="agent-a-1-t1",
            agent="agent-a",
            status="succeeded",
            exit_code=0,
            duration_seconds=1.5,
            issue="5",
            started_at="2026-01-02T00:00:00.000000Z",
            finished_at="2026-01-02T00:00:01.500000Z",
            log_path=str(log_path),
        ).to_dict(),
    )
    (logs_dir / "usage.jsonl").write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "ts": "2026-01-02T00:00:01.000000Z",
                        "agent": "agent-a",
                        "input_tokens": 10,
                        "output_tokens": 5,
                        "total_tokens": 15,
                        "cost_usd": 0.01,
                        "log": str(log_path),
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    return cfg_dir, logs_dir, "agent-a-1-t1"


def test_ctl_cli_imports_are_lightweight() -> None:
    code = (
        "import sys\n"
        "import agent_orc.ctl_cli, agent_orc.client\n"
        "bad = [m for m in ('crewai', 'aiohttp', 'questionary', 'croniter') "
        "if m in sys.modules]\n"
        "assert not bad, bad\n"
        "print('ok')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_global_flags_before_and_after_subcommand(
    tmp_path: Path, fake_cli: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg_dir, _logs, run_id = _seed_offline(tmp_path, fake_cli)
    base = ["--repo-root", str(tmp_path), "--config-dir", str(cfg_dir)]
    code, out, err = _run_cli(capsys, [*base, "--json", "runs"])
    assert code == 0 and err == ""
    payload = json.loads(out)
    assert payload["ok"] is True
    assert payload["offline"] is True
    assert payload["runs"][0]["run_id"] == run_id

    code, out, err = _run_cli(capsys, ["runs", "--json", *base])
    assert code == 0 and err == ""
    assert json.loads(out)["runs"][0]["run_id"] == run_id
    code, out, err = _run_cli(
        capsys, ["--timeout=5", "runs", "--repo-root", str(tmp_path), "--config-dir", str(cfg_dir)]
    )
    assert code == 0 and run_id in out


def test_missing_daemon_status_exits_4_json_and_text(
    tmp_path: Path, fake_cli: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg_dir, _logs, _run_id = _seed_offline(tmp_path, fake_cli)
    args = ["--repo-root", str(tmp_path), "--config-dir", str(cfg_dir)]
    code, out, err = _run_cli(capsys, ["status", *args, "--json"])
    assert code == 4
    assert err == ""
    payload = json.loads(out)
    assert payload["ok"] is False
    assert payload["schema_version"] == 1
    assert payload["exit_code"] == 4

    code, out, err = _run_cli(capsys, ["status", *args])
    assert code == 4
    assert out == ""
    assert "orcctl:" in err

    code, out, err = _run_cli(capsys, ["slots", *args, "--json"])
    assert code == 4


def test_offline_runs_stats_logs_worktrees_config_housekeeping(
    tmp_path: Path, fake_cli: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg_dir, logs_dir, run_id = _seed_offline(tmp_path, fake_cli)
    args = ["--repo-root", str(tmp_path), "--config-dir", str(cfg_dir)]

    code, out, err = _run_cli(capsys, ["runs", *args])
    assert code == 0 and err == ""
    assert run_id in out and "succeeded" in out
    code, out, _ = _run_cli(
        capsys, ["runs", *args, "--json", "--agent", "agent-a", "--status", "succeeded"]
    )
    assert code == 0
    payload = json.loads(out)
    assert payload["runs"][0]["run_id"] == run_id
    code, out, _ = _run_cli(capsys, ["runs", *args, "--json", "--since", "1h"])
    assert code == 0
    assert json.loads(out)["total"] == 0

    code, out, err = _run_cli(capsys, ["stats", *args])
    assert code == 0 and err == ""
    assert "runs: total=1" in out
    assert "tokens: input=10 output=5 total=15" in out
    assert "agent agent-a:" in out
    code, out, _ = _run_cli(capsys, ["stats", *args, "--json"])
    assert json.loads(out)["stats"]["total_tokens"] == 15

    code, out, _ = _run_cli(capsys, ["logs", run_id, *args, "--tail", "2"])
    assert code == 0
    assert out == "line-2\nline-3\n"
    code, out, _ = _run_cli(
        capsys, ["logs", run_id, *args, "--json", "--offset", "0", "--limit", "6"]
    )
    assert code == 0
    assert json.loads(out)["content"] == "line-1"
    code, out, err = _run_cli(capsys, ["logs", run_id, *args])
    assert code == 0
    assert out == "line-1\nline-2\nline-3\n"
    code, out, _ = _run_cli(capsys, ["logs", "missing-run", *args, "--json"])
    assert code == 1
    assert json.loads(out)["ok"] is False

    # Traversal-guarded offline log path.
    append_run_record(
        logs_dir,
        RunRecord(
            run_id="agent-a-1-outside",
            agent="agent-a",
            status="succeeded",
            log_path=str(tmp_path / "outside.log"),
        ).to_dict(),
    )
    (tmp_path / "outside.log").write_text("secret\n", encoding="utf-8")
    code, out, _ = _run_cli(capsys, ["logs", "agent-a-1-outside", *args, "--json"])
    assert code == 1
    assert "outside the logs directory" in json.loads(out)["error"]

    # Worktrees offline.
    subprocess.run(["git", "init", "-b", "main"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "orc-test@example.com"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "orc-test"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    (tmp_path / "README.md").write_text("test\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=tmp_path, check=True, capture_output=True)
    worktree = create_worktree(tmp_path, tmp_path / ".orc" / "worktrees", "agent-a-1")
    write_resume_issue(worktree, "8")
    code, out, err = _run_cli(capsys, ["worktrees", *args])
    assert code == 0 and err == ""
    assert worktree.path.name in out
    code, out, _ = _run_cli(capsys, ["worktrees", *args, "--json"])
    payload = json.loads(out)
    assert payload["offline"] is True
    assert payload["worktrees"][0]["issue"] == "8"

    # Config show offline: plain YAML and JSON.
    code, out, err = _run_cli(capsys, ["config", "show", *args])
    assert code == 0 and err == ""
    parsed = yaml.safe_load(out)
    assert "agent-a" in parsed["agents"]
    code, out, _ = _run_cli(capsys, ["config", "show", *args, "--json"])
    payload = json.loads(out)
    assert payload["offline"] is True
    assert payload["overrides"] == {}

    # Housekeeping offline removes an expired log.
    old_log = logs_dir / "agent-a" / "run-1-old.log"
    old_log.write_text("old\n", encoding="utf-8")
    old_time = (datetime.now(UTC) - timedelta(days=10)).timestamp()
    os.utime(old_log, (old_time, old_time))
    code, out, err = _run_cli(capsys, ["housekeeping", "run", *args])
    assert code == 0 and err == ""
    assert "removed_logs=1" in out
    assert not old_log.exists()
    code, out, _ = _run_cli(capsys, ["housekeeping", "run", *args, "--json"])
    assert json.loads(out)["offline"] is True
    code, out, _ = _run_cli(capsys, ["events", *args, "--json"])
    assert code == 4


def test_offline_config_and_usage_errors_exit_2(
    tmp_path: Path, fake_cli: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg_dir, _logs, _run_id = _seed_offline(tmp_path, fake_cli)
    args = ["--repo-root", str(tmp_path), "--config-dir", str(cfg_dir)]

    code, out, err = _run_cli(capsys, ["runs", *args, "--since", "yesterday", "--json"])
    assert code == 2 and err == ""
    payload = json.loads(out)
    assert payload["ok"] is False and payload["exit_code"] == 2

    code, _out, err = _run_cli(capsys, ["runs", *args, "--limit", "-1"])
    assert code == 2 and "orcctl:" in err

    code, _out, err = _run_cli(capsys, [])
    assert code == 2 and "orcctl:" in err

    code, _out, err = _run_cli(capsys, ["--json"])
    assert code == 2

    code, _out, err = _run_cli(capsys, ["runs", "--timeout", "nope", *args])
    assert code == 2

    code, _out, err = _run_cli(capsys, ["runs", "--timeout", "0", *args])
    assert code == 2

    code, _out, err = _run_cli(capsys, ["runs", "--repo-root"])
    assert code == 2

    # Missing config file makes offline config show a config error (exit 2).
    missing = tmp_path / "empty"
    missing.mkdir()
    code, out, _ = _run_cli(
        capsys,
        ["config", "show", "--repo-root", str(tmp_path), "--config-dir", str(missing), "--json"],
    )
    assert code == 2
    assert json.loads(out)["ok"] is False


def test_online_commands_and_json_contract(
    tmp_path: Path, fake_cli: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg_dir, logs_dir, run_id = _seed_offline(tmp_path, fake_cli)
    state = DaemonState()
    slot = SlotState(slot_id="agent-a#1", agent="agent-a", parallel_id=1, state="idle")
    state.register_slot(slot)
    active = RunRecord(
        run_id=run_id,
        agent="agent-a",
        status="running",
        issue="5",
        started_at="2026-01-02T00:00:00.000000Z",
        log_path=str(logs_dir / "agent-a" / "run-1-t1.log"),
        turn_count=4,
        idle_seconds=1.5,
        current_activity="tool_use: bash",
    )
    record = active
    state.start_run(active)
    api = _start_threaded(tmp_path, state)
    args = ["--repo-root", str(tmp_path), "--config-dir", str(cfg_dir)]
    try:
        code, out, err = _run_cli(capsys, ["status", *args, "--json"])
        assert code == 0 and err == ""
        health = json.loads(out)
        assert health["ok"] is True
        assert health["pid"] == os.getpid()
        assert health["slots_total"] == 1
        assert health["active_runs"][0]["turn_count"] == 4

        code, out, err = _run_cli(capsys, ["status", *args])
        assert code == 0 and err == ""
        assert "daemon: running" in out
        assert "active run:" in out
        assert "turns=4" in out and "activity=tool_use: bash" in out

        code, out, _ = _run_cli(capsys, ["slots", *args, "--json"])
        assert json.loads(out)["slots"][0]["slot_id"] == "agent-a#1"
        code, out, _ = _run_cli(capsys, ["slots", *args])
        assert "agent-a#1" in out

        code, out, _ = _run_cli(capsys, ["runs", *args, "--json"])
        payload = json.loads(out)
        assert payload["runs"][0]["run_id"] == run_id
        assert payload["runs"][0]["turn_count"] == 4
        code, out, _ = _run_cli(capsys, ["runs", *args])
        assert "turns=4" in out and "idle=1.5s" in out

        code, out, _ = _run_cli(capsys, ["stats", *args, "--json"])
        payload = json.loads(out)
        assert payload["ok"] is True
        assert payload["stats"]["total_tokens"] == 15

        code, out, _ = _run_cli(capsys, ["logs", run_id, *args])
        assert code == 0
        assert out == "line-1\nline-2\nline-3\n"

        code, out, _ = _run_cli(capsys, ["logs", "missing-run", *args, "--json"])
        assert code == 1  # 404 maps to exit 1
        assert json.loads(out)["ok"] is False

        code, out, _ = _run_cli(capsys, ["worktrees", *args, "--json"])
        assert json.loads(out)["ok"] is True
        assert "offline" not in json.loads(out)

        code, out, _ = _run_cli(capsys, ["config", "show", *args, "--json"])
        payload = json.loads(out)
        assert payload["overrides"] == {}
        assert "offline" not in payload

        code, out, _ = _run_cli(capsys, ["housekeeping", "run", *args, "--json"])
        assert json.loads(out)["ok"] is True

        # Event streaming with --limit and --json (NDJSON lines).
        async def publish_events() -> None:
            await asyncio.sleep(0.2)
            for index in range(3):
                messaging.publish("test.topic", {"index": index})
                await asyncio.sleep(0.02)

        def publisher() -> None:
            asyncio.run(publish_events())

        thread = threading.Thread(target=publisher, daemon=True)
        thread.start()
        code, out, err = _run_cli(
            capsys, ["events", *args, "--topics", "test.topic", "--limit", "2", "--json"]
        )
        thread.join(timeout=5)
        assert code == 0 and err == ""
        lines = [json.loads(line) for line in out.strip().splitlines()]
        assert len(lines) == 2
        assert lines[0]["topic"] == "test.topic"
        assert lines[0]["payload"] == {"index": 0}

        # Event streaming plain text.
        thread = threading.Thread(target=publisher, daemon=True)
        thread.start()
        code, out, err = _run_cli(
            capsys, ["events", *args, "--topics", "test.topic", "--limit", "1"]
        )
        thread.join(timeout=5)
        assert code == 0 and err == ""
        assert "test.topic" in out

        # Polling every few ms until the events subscription exists avoids a race.
        code, out, err = _run_cli(capsys, ["events", *args, "--limit", "0", "--json"])
        assert code == 0 and out == ""

        # Follow an inactive run via SSE.
        state.finish_run(record, logs_dir)
        code, out, err = _run_cli(
            capsys, ["logs", run_id, *args, "--follow", "--tail", "1", "--json"]
        )
        assert code == 0 and err == ""
        follow_events = [json.loads(line) for line in out.strip().splitlines()]
        assert follow_events[-1]["content"] == "line-3\n"
    finally:
        api.stop()


def test_online_config_show_plain_and_worktrees_text(
    tmp_path: Path, fake_cli: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg_dir, _logs, _run_id = _seed_offline(tmp_path, fake_cli)
    state = DaemonState()
    api = _start_threaded(tmp_path, state)
    args = ["--repo-root", str(tmp_path), "--config-dir", str(cfg_dir)]
    try:
        code, out, err = _run_cli(capsys, ["config", "show", *args])
        assert code == 0 and err == ""
        assert "agents:" in out
        code, out, err = _run_cli(capsys, ["worktrees", *args])
        assert code == 0 and err == ""
        assert out == "no worktrees\n"
        code, out, err = _run_cli(capsys, ["housekeeping", "run", *args])
        assert code == 0 and err == ""
        assert "housekeeping:" in out
    finally:
        api.stop()


def test_unknown_command_and_help(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, err = _run_cli(capsys, ["nope", "--json"])
    assert code == 2 and err == ""
    assert json.loads(out)["ok"] is False
    code, _out, err = _run_cli(capsys, ["slots", "--bad-flag"])
    assert code == 2
    with pytest.raises(SystemExit) as exc:
        ctl_cli.main(["--help"])
    assert exc.value.code == 0
    capsys.readouterr()
