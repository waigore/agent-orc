"""Antigravity (`agy`) CLI provider: headless print + permission skip."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

PROVIDER_NAME = "agy"


def is_agy_command(command: Sequence[str]) -> bool:
    if not command:
        return False
    binary = Path(command[0]).name
    return binary == "agy" or binary.startswith("agy.")
