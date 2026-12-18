"""Command Code (`cmd`) CLI provider: headless print + --yolo auto permissions."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

PROVIDER_NAME = "cmd"


def is_cmd_command(command: Sequence[str]) -> bool:
    if not command:
        return False
    binary = Path(command[0]).name
    return binary == "cmd" or binary.startswith("cmd.")
