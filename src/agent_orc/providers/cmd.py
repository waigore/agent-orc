"""Command Code (`cmd`) CLI provider: headless print + --yolo auto permissions."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

PROVIDER_NAME = "cmd"

DEFAULT_MAX_TURNS = 200
EXIT_MAX_TURNS_REACHED = 8
MAX_CONTINUATION_ITERATIONS = 5
DEFAULT_MAX_CONTINUATIONS = MAX_CONTINUATION_ITERATIONS - 1
DEFAULT_MAX_NO_PROGRESS_CONTINUATIONS = 2


def is_cmd_command(command: Sequence[str]) -> bool:
    if not command:
        return False
    binary = Path(command[0]).name
    return (
        binary == "cmd"
        or binary.startswith("cmd.")
        or binary == "commandcode"
        or binary.startswith("commandcode.")
    )


def command_has_max_turns(command: Sequence[str]) -> bool:
    return any(part == "--max-turns" or part.startswith("--max-turns=") for part in command)


def ensure_max_turns(
    command: Sequence[str],
    max_turns: int = DEFAULT_MAX_TURNS,
) -> list[str]:
    """Append ``--max-turns <n>`` when missing so headless runs use the configured turn cap."""
    cmd = list(command)
    if not is_cmd_command(cmd) or command_has_max_turns(cmd):
        return cmd
    return cmd + ["--max-turns", str(max_turns)]


def build_continuation_prompt(
    original_prompt: str,
    *,
    iteration: int,
    max_iterations: int = MAX_CONTINUATION_ITERATIONS,
) -> str:
    """Wrap the original prompt with continuation instructions after a max-turns exit."""
    return (
        f"Continuation (iteration {iteration}/{max_iterations}): the previous run reached "
        "the max-turns limit before finishing. You are in the same git worktree. "
        "First inspect `git status`, `git diff`, and `git log -n 5` to see what work is "
        "already in progress, then continue and finish the task without redoing completed work.\n\n"
        f"{original_prompt}"
    )
