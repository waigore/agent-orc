"""E2E smoke: trivial prompt per installed provider → usage.jsonl row.

Skips a provider only when its CLI is missing from PATH. If the CLI is present
but no usable usage row is recorded, the test fails.

Run: pytest -m e2e tests/e2e/test_usage_smoke.py
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
import yaml

from agent_orc.config import load_config
from agent_orc.crew.factory import run_skill_once
from agent_orc.usage import usage_ledger_path

PROMPT = "Reply with exactly: ping. Do not use tools."


def _write_smoke_config(
    cfg_dir: Path,
    *,
    provider_name: str,
    command: list[str],
) -> None:
    cfg_dir.mkdir(parents=True, exist_ok=True)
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
                },
                "providers": {provider_name: {"command": command}},
                "agents": {
                    "usage-smoke-agent": {
                        "skill": "usage-smoke-agent",
                        "provider": provider_name,
                        "enabled": True,
                        "prompt": PROMPT,
                    }
                },
            }
        ),
        encoding="utf-8",
    )


def _assert_usage_row(logs_dir: Path, *, provider_hint: str) -> dict:
    ledger = usage_ledger_path(logs_dir)
    assert ledger.is_file(), f"expected usage ledger at {ledger}"
    lines = [ln for ln in ledger.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert lines, "usage.jsonl is empty"
    row = json.loads(lines[-1])
    assert row.get("agent") == "usage-smoke-agent"
    provider = str(row.get("provider", ""))
    assert provider_hint in provider or provider, row
    total = row.get("total_tokens")
    if total is None:
        parts = [row.get("input_tokens"), row.get("output_tokens")]
        known = [p for p in parts if isinstance(p, int)]
        assert known and sum(known) > 0, row
    else:
        assert isinstance(total, int) and total > 0, row
    return row


@pytest.mark.e2e
def test_grok_usage_smoke(temp_git_repo: Path, tmp_path: Path) -> None:
    binary = shutil.which("grok") or shutil.which("cursor-agent")
    if not binary:
        pytest.skip("grok/cursor-agent not on PATH")
    cfg_dir = tmp_path / ".orc"
    _write_smoke_config(
        cfg_dir,
        provider_name="grok",
        command=[
            binary,
            "-p",
            "{prompt}",
            "--cwd",
            "{workdir}",
            "--always-approve",
        ],
    )
    config = load_config(cfg_dir)
    logs = tmp_path / "logs"
    code = run_skill_once(
        config.agents["usage-smoke-agent"],
        config,
        workdir=temp_git_repo,
        logs_dir=logs,
    )
    assert code == 0
    _assert_usage_row(logs, provider_hint="grok")


@pytest.mark.e2e
def test_hermes_usage_smoke(temp_git_repo: Path, tmp_path: Path) -> None:
    binary = shutil.which("hermes")
    if not binary:
        pytest.skip("hermes not on PATH")
    cfg_dir = tmp_path / ".orc"
    _write_smoke_config(
        cfg_dir,
        provider_name="hermes",
        command=[
            binary,
            "-z",
            "{prompt}",
            "--yolo",
            "--in",
            "{workdir}",
        ],
    )
    config = load_config(cfg_dir)
    logs = tmp_path / "logs"
    code = run_skill_once(
        config.agents["usage-smoke-agent"],
        config,
        workdir=temp_git_repo,
        logs_dir=logs,
        repo_root=temp_git_repo,
    )
    assert code == 0
    _assert_usage_row(logs, provider_hint="hermes")


@pytest.mark.e2e
def test_opencode_usage_smoke(temp_git_repo: Path, tmp_path: Path) -> None:
    binary = shutil.which("opencode")
    if not binary:
        pytest.skip("opencode not on PATH")
    cfg_dir = tmp_path / ".orc"
    _write_smoke_config(
        cfg_dir,
        provider_name="opencode",
        command=[binary, "run", "--auto", "{prompt}"],
    )
    config = load_config(cfg_dir)
    logs = tmp_path / "logs"
    code = run_skill_once(
        config.agents["usage-smoke-agent"],
        config,
        workdir=temp_git_repo,
        logs_dir=logs,
    )
    assert code == 0
    _assert_usage_row(logs, provider_hint="opencode")
