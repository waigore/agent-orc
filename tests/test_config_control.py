from __future__ import annotations

import math
from pathlib import Path

import pytest
import yaml

from agent_orc.config import ConfigError, load_config


def _write_config(cfg_dir: Path, orchestrator: dict) -> None:
    cfg_dir.mkdir(parents=True, exist_ok=True)
    data = {
        "orchestrator": orchestrator,
        "providers": {"fake": {"command": ["python3", "x"]}},
        "agents": {
            "a": {
                "skill": "a",
                "provider": "fake",
                "enabled": True,
                "prompt": "hi",
            }
        },
    }
    (cfg_dir / "config.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")


def test_control_and_housekeeping_defaults(tmp_path: Path) -> None:
    cfg_dir = tmp_path / ".orc"
    _write_config(cfg_dir, {})
    config = load_config(cfg_dir)
    orch = config.orchestrator
    assert orch.control_enabled is True
    assert orch.control_host == "127.0.0.1"
    assert orch.control_port == 0
    assert orch.log_retention_days == 5
    assert orch.housekeeping_interval_seconds == 3600.0


@pytest.mark.parametrize("host", ["127.0.0.1", "::1", "localhost"])
def test_control_host_accepts_loopback(tmp_path: Path, host: str) -> None:
    cfg_dir = tmp_path / ".orc"
    _write_config(
        cfg_dir,
        {
            "control_host": host,
            "control_port": 8123,
            "log_retention_days": 0,
            "housekeeping_interval_seconds": 0,
            "control_enabled": False,
        },
    )
    config = load_config(cfg_dir)
    assert config.orchestrator.control_host == host
    assert config.orchestrator.control_port == 8123
    assert config.orchestrator.log_retention_days == 0
    assert config.orchestrator.housekeeping_interval_seconds == 0.0
    assert config.orchestrator.control_enabled is False


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.5", "", "   "])
def test_control_host_rejects_non_loopback(tmp_path: Path, host: str) -> None:
    cfg_dir = tmp_path / ".orc"
    _write_config(cfg_dir, {"control_host": host})
    with pytest.raises(ConfigError, match="control_host"):
        load_config(cfg_dir)


@pytest.mark.parametrize("port", [-1, 65536, True, "8080", 80.0])
def test_control_port_validation(tmp_path: Path, port: object) -> None:
    cfg_dir = tmp_path / ".orc"
    _write_config(cfg_dir, {"control_port": port})
    with pytest.raises(ConfigError, match="control_port"):
        load_config(cfg_dir)


@pytest.mark.parametrize("value", [-1, True, 1.5, "5"])
def test_log_retention_days_validation(tmp_path: Path, value: object) -> None:
    cfg_dir = tmp_path / ".orc"
    _write_config(cfg_dir, {"log_retention_days": value})
    with pytest.raises(ConfigError, match="log_retention_days"):
        load_config(cfg_dir)


def test_log_retention_days_rejects_bool_and_housekeeping_rejects_nonfinite(
    tmp_path: Path,
) -> None:
    cfg_dir = tmp_path / ".orc"
    _write_config(cfg_dir, {"log_retention_days": True})
    with pytest.raises(ConfigError):
        load_config(cfg_dir)
    _write_config(cfg_dir, {"housekeeping_interval_seconds": math.inf})
    with pytest.raises(ConfigError, match="housekeeping_interval_seconds"):
        load_config(cfg_dir)
    _write_config(cfg_dir, {"housekeeping_interval_seconds": -1})
    with pytest.raises(ConfigError, match="housekeeping_interval_seconds"):
        load_config(cfg_dir)


def test_control_enabled_requires_bool(tmp_path: Path) -> None:
    cfg_dir = tmp_path / ".orc"
    _write_config(cfg_dir, {"control_enabled": "yes"})
    with pytest.raises(ConfigError, match="control_enabled"):
        load_config(cfg_dir)
