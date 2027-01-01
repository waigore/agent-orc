from __future__ import annotations

import json
from pathlib import Path

from agent_orc.providers.grok import ensure_output_format_json, is_grok_command
from agent_orc.providers.hermes import ensure_usage_file
from agent_orc.usage import (
    RunUsage,
    append_usage,
    parse_grok_stdout,
    parse_hermes_usage_file,
    parse_opencode_export,
    record_complete_usage,
    usage_ledger_path,
)


def test_append_usage_jsonl(tmp_path: Path) -> None:
    path = append_usage(tmp_path, {"agent": "a", "total_tokens": 3})
    append_usage(tmp_path, {"agent": "b", "total_tokens": 5})
    assert path == usage_ledger_path(tmp_path)
    lines = path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0])["agent"] == "a"
    assert json.loads(lines[1])["total_tokens"] == 5


def test_record_complete_usage_skips_empty(tmp_path: Path) -> None:
    assert (
        record_complete_usage(
            tmp_path,
            RunUsage(input_tokens=0, output_tokens=0),
            agent="x",
            parallel_id=1,
            issue="none",
            log="/tmp/x.log",
        )
        is None
    )
    assert not usage_ledger_path(tmp_path).exists()


def test_record_complete_usage_skips_incomplete(tmp_path: Path) -> None:
    assert (
        record_complete_usage(
            tmp_path,
            RunUsage(incomplete=True, total_tokens=99),
            agent="x",
            parallel_id=1,
            issue="none",
            log="/tmp/x.log",
        )
        is None
    )


def test_record_complete_usage_appends(tmp_path: Path) -> None:
    row = record_complete_usage(
        tmp_path,
        RunUsage(provider="grok", input_tokens=10, output_tokens=2, total_tokens=12),
        agent="review",
        parallel_id=2,
        issue="42",
        log="/tmp/run.log",
        provider_name="grok",
    )
    assert row is not None
    assert row["agent"] == "review"
    assert row["parallel_id"] == 2
    assert row["total_tokens"] == 12
    assert "ts" in row
    lines = usage_ledger_path(tmp_path).read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1


def test_parse_grok_stdout_complete() -> None:
    payload = {
        "type": "result",
        "sessionId": "sess-1",
        "num_turns": 2,
        "total_cost_usd": 0.01,
        "usage": {
            "input_tokens": 100,
            "output_tokens": 20,
            "cache_read_input_tokens": 50,
            "cache_creation_input_tokens": 0,
            "reasoning_tokens": 5,
            "total_tokens": 170,
        },
        "modelUsage": {"grok-4.6": {"inputTokens": 100, "outputTokens": 20}},
    }
    usage = parse_grok_stdout(json.dumps(payload))
    assert usage is not None
    assert usage.has_usable_tokens()
    assert usage.input_tokens == 100
    assert usage.output_tokens == 20
    assert usage.cache_read_tokens == 50
    assert usage.total_tokens == 170
    assert usage.cost_usd == 0.01
    assert usage.model == "grok-4.6"
    assert usage.session_id == "sess-1"


def test_parse_grok_stdout_incomplete() -> None:
    payload = {"usage_is_incomplete": True, "usage": {"input_tokens": 1, "output_tokens": 1}}
    usage = parse_grok_stdout(json.dumps(payload))
    assert usage is not None
    assert usage.incomplete is True
    assert not usage.has_usable_tokens()


def test_parse_grok_ndjson_end_line() -> None:
    text = "\n".join(
        [
            json.dumps({"type": "usage", "usage": {"input_tokens": 1, "output_tokens": 1}}),
            json.dumps(
                {
                    "type": "end",
                    "usage": {
                        "input_tokens": 80,
                        "output_tokens": 10,
                        "total_tokens": 90,
                    },
                }
            ),
        ]
    )
    usage = parse_grok_stdout(text)
    assert usage is not None
    assert usage.total_tokens == 90


def test_parse_hermes_usage_file(tmp_path: Path) -> None:
    path = tmp_path / "u.json"
    path.write_text(
        json.dumps(
            {
                "input_tokens": 11,
                "output_tokens": 3,
                "cache_read_tokens": 2,
                "total_tokens": 14,
                "total_including_auxiliary": 20,
                "estimated_cost_usd": 0.002,
                "api_calls": 4,
                "model": "m1",
                "provider": "openai",
                "session_id": "h1",
            }
        ),
        encoding="utf-8",
    )
    usage = parse_hermes_usage_file(path)
    assert usage is not None
    assert usage.total_tokens == 20
    assert usage.api_calls == 4
    assert usage.model == "m1"


def test_parse_hermes_interrupted(tmp_path: Path) -> None:
    path = tmp_path / "u.json"
    path.write_text(json.dumps({"interrupted": True, "total_tokens": 9}), encoding="utf-8")
    usage = parse_hermes_usage_file(path)
    assert usage is not None
    assert usage.incomplete is True


def test_parse_opencode_export() -> None:
    data = {
        "info": {
            "id": "ses_abc",
            "cost": 0.05,
            "model": {"providerID": "opencode-go", "modelID": "qwen3.8-max"},
            "tokens": {
                "input": 100,
                "output": 8,
                "reasoning": 2,
                "cache": {"read": 40, "write": 0},
            },
        }
    }
    usage = parse_opencode_export(data)
    assert usage is not None
    assert usage.input_tokens == 100
    assert usage.output_tokens == 8
    assert usage.reasoning_tokens == 2
    assert usage.cache_read_tokens == 40
    assert usage.total_tokens == 110
    assert usage.cost_usd == 0.05
    assert usage.model == "opencode-go/qwen3.8-max"
    assert usage.session_id == "ses_abc"


def test_ensure_output_format_json() -> None:
    assert is_grok_command(["grok", "-p", "hi"])
    assert is_grok_command(["cursor-agent", "-p", "hi"])
    out = ensure_output_format_json(["grok", "-p", "hi", "--always-approve"])
    assert out[-2:] == ["--output-format", "json"]
    kept = ["grok", "-p", "hi", "--output-format", "streaming-json"]
    assert ensure_output_format_json(kept) == kept


def test_ensure_usage_file(tmp_path: Path) -> None:
    path = tmp_path / "usage.json"
    out = ensure_usage_file(["hermes", "-z", "hi", "--yolo"], path)
    assert out[-2:] == ["--usage-file", str(path)]
    kept = ["hermes", "-z", "hi", "--usage-file", "/x"]
    assert ensure_usage_file(kept, path) == kept


def test_run_skill_once_records_grok_usage(temp_git_repo: Path, tmp_path: Path) -> None:
    import yaml

    from agent_orc.config import load_config
    from agent_orc.crew.factory import run_skill_once
    from agent_orc.messaging import clear_subscribers, subscribe

    # Binary basename must be "grok" so is_grok_command matches.
    grok_shim = tmp_path / "bin" / "grok"
    grok_shim.parent.mkdir()
    grok_shim.write_text(
        "#!/usr/bin/env python3\n"
        "import json\n"
        "print(json.dumps({\n"
        "  'type': 'result',\n"
        "  'sessionId': 's1',\n"
        "  'usage': {'input_tokens': 15, 'output_tokens': 4, 'total_tokens': 19},\n"
        "  'modelUsage': {'grok-test': {}},\n"
        "  'total_cost_usd': 0.001,\n"
        "}))\n",
        encoding="utf-8",
    )
    grok_shim.chmod(0o755)

    cfg_dir = tmp_path / ".orc"
    cfg_dir.mkdir()
    (cfg_dir / "config.yaml").write_text(
        yaml.dump(
            {
                "orchestrator": {
                    "cooldown_seconds": 0,
                    "gate_backoff_max_seconds": 60,
                    "stagger_seconds": 0,
                    "worktrees_dir": ".orc/worktrees",
                    "logs_dir": ".orc/logs",
                    "repo_root": ".",
                    "pull_before_run": False,
                    "default_branch": "main",
                    "preserve_unfinished_work": False,
                },
                "providers": {
                    "grok": {
                        "command": [
                            str(grok_shim),
                            "-p",
                            "{prompt}",
                            "--cwd",
                            "{workdir}",
                        ],
                    }
                },
                "agents": {
                    "usage-agent": {
                        "skill": "usage-agent",
                        "provider": "grok",
                        "enabled": True,
                        "prompt": "ping",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    config = load_config(cfg_dir)
    agent = config.agents["usage-agent"]
    logs = tmp_path / "logs"
    ends: list[dict] = []
    clear_subscribers()
    subscribe("skill.end", lambda p: ends.append(p))
    try:
        code = run_skill_once(agent, config, workdir=temp_git_repo, logs_dir=logs)
    finally:
        clear_subscribers()
    assert code == 0
    ledger = usage_ledger_path(logs)
    assert ledger.is_file()
    row = json.loads(ledger.read_text(encoding="utf-8").strip().splitlines()[-1])
    assert row["agent"] == "usage-agent"
    assert row["total_tokens"] == 19
    assert ends and ends[0]["usage"]["total_tokens"] == 19


def test_run_skill_once_skips_usage_on_nonzero(temp_git_repo: Path, tmp_path: Path) -> None:
    import yaml

    from agent_orc.config import load_config
    from agent_orc.crew.factory import run_skill_once

    script = tmp_path / "fail.py"
    script.write_text(
        "#!/usr/bin/env python3\nimport sys\nprint('nope')\nsys.exit(3)\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    cfg_dir = tmp_path / ".orc"
    cfg_dir.mkdir()
    (cfg_dir / "config.yaml").write_text(
        yaml.dump(
            {
                "orchestrator": {
                    "cooldown_seconds": 0,
                    "gate_backoff_max_seconds": 60,
                    "stagger_seconds": 0,
                    "worktrees_dir": ".orc/worktrees",
                    "logs_dir": ".orc/logs",
                    "repo_root": ".",
                    "pull_before_run": False,
                    "default_branch": "main",
                    "preserve_unfinished_work": False,
                },
                "providers": {"fake": {"command": [str(script)]}},
                "agents": {
                    "fail-agent": {
                        "skill": "fail-agent",
                        "provider": "fake",
                        "enabled": True,
                        "prompt": "x",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    config = load_config(cfg_dir)
    logs = tmp_path / "logs"
    code = run_skill_once(config.agents["fail-agent"], config, workdir=temp_git_repo, logs_dir=logs)
    assert code == 3
    assert not usage_ledger_path(logs).exists()
