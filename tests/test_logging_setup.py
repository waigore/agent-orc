from __future__ import annotations

import logging
import logging.handlers
from pathlib import Path

from agent_orc.logging_setup import setup_orchestrator_logging


def test_setup_orchestrator_logging_rotates_daily(tmp_path: Path) -> None:
    root = logging.getLogger("agent_orc")
    try:
        path = setup_orchestrator_logging(tmp_path / "logs", retention_days=3)
        assert path == tmp_path / "logs" / "orchestrator.log"
        assert path.exists()
        file_handlers = [
            handler
            for handler in root.handlers
            if isinstance(handler, logging.handlers.TimedRotatingFileHandler)
        ]
        assert len(file_handlers) == 1
        handler = file_handlers[0]
        assert handler.when == "MIDNIGHT"
        assert handler.interval == 86400
        assert handler.backupCount == 3
        assert handler.utc is True
        assert handler.encoding == "utf-8"
    finally:
        root.handlers.clear()


def test_setup_orchestrator_logging_zero_retention_keeps_all(tmp_path: Path) -> None:
    root = logging.getLogger("agent_orc")
    try:
        setup_orchestrator_logging(tmp_path / "logs", retention_days=0)
        handler = next(
            h for h in root.handlers if isinstance(h, logging.handlers.TimedRotatingFileHandler)
        )
        assert handler.backupCount == 0
    finally:
        root.handlers.clear()
