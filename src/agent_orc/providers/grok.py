"""Grok / cursor-agent CLI provider: usage capture via headless JSON output."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

PROVIDER_NAME = "grok"

_GROK_BINARIES = frozenset({"grok", "cursor-agent"})


def is_grok_command(command: Sequence[str]) -> bool:
    if not command:
        return False
    binary = Path(command[0]).name
    return binary in _GROK_BINARIES or binary.startswith("grok.")


def command_has_output_format(command: Sequence[str]) -> bool:
    i = 0
    while i < len(command):
        part = command[i]
        if part == "--output-format":
            return True
        if part.startswith("--output-format="):
            return True
        i += 1
    return False


def ensure_output_format_json(command: Sequence[str]) -> list[str]:
    """Append ``--output-format json`` when missing so spend fields appear on stdout."""
    cmd = list(command)
    if not is_grok_command(cmd) or command_has_output_format(cmd):
        return cmd
    return cmd + ["--output-format", "json"]
