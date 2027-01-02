"""Signal handling: warn/confirm on SIGINT/SIGTERM; always force on SIGHUP; kill children."""

from __future__ import annotations

import logging
import os
import signal
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from agent_orc.providers.opencode import delete_session as delete_opencode_session
from agent_orc.worktree import (
    RESUME_META_SUFFIX,
    WorktreeSession,
    delete_worktree,
    touch_resume_meta,
    worktree_current_branch,
    worktree_has_unfinished_work,
)

logger = logging.getLogger("agent_orc.shutdown")

# agy exits on SIGINT/SIGTERM in ~0.3s (finished_reason interrupted); wait before SIGKILL.
_AGY_SOFT_KILL_GRACE_SECONDS = 2.0


@dataclass(frozen=True)
class OpenCodeSessionRef:
    session_id: str
    cwd: Path
    binary: str = "opencode"


@dataclass(frozen=True)
class ChildProcessRef:
    """Tracked provider CLI (process-group leader from start_new_session)."""

    pid: int
    soft_interrupt: bool = False


@dataclass
class ShutdownController:
    confirm_fn: Callable[[str], bool] | None = None
    active_pids: set[int] = field(default_factory=set)
    active_children: dict[int, ChildProcessRef] = field(default_factory=dict)
    active_worktrees: list[WorktreeSession] = field(default_factory=list)
    active_opencode_sessions: list[OpenCodeSessionRef] = field(default_factory=list)
    soft_kill_grace_seconds: float = _AGY_SOFT_KILL_GRACE_SECONDS
    _force_count: int = 0
    shutting_down: bool = False

    def register_pid(self, pid: int, *, soft_interrupt: bool = False) -> None:
        self.active_pids.add(pid)
        self.active_children[pid] = ChildProcessRef(pid=pid, soft_interrupt=soft_interrupt)

    def unregister_pid(self, pid: int) -> None:
        self.active_pids.discard(pid)
        self.active_children.pop(pid, None)

    def register_worktree(self, session: WorktreeSession) -> None:
        self.active_worktrees.append(session)

    def unregister_worktree(self, session: WorktreeSession) -> None:
        self.active_worktrees = [w for w in self.active_worktrees if w is not session]

    def register_opencode_session(self, ref: OpenCodeSessionRef) -> None:
        self.active_opencode_sessions.append(ref)

    def unregister_opencode_session(self, session_id: str) -> None:
        self.active_opencode_sessions = [
            r for r in self.active_opencode_sessions if r.session_id != session_id
        ]

    def install(self) -> None:
        signal.signal(signal.SIGINT, self._handle_sigint)
        if hasattr(signal, "SIGTERM"):
            signal.signal(signal.SIGTERM, self._handle_sigint)
        # Terminal/SSH hangup: no confirm — provider CLIs use start_new_session
        # so default SIGHUP on the orc alone leaves them as PPID-1 orphans.
        if hasattr(signal, "SIGHUP"):
            signal.signal(signal.SIGHUP, self._handle_sighup)

    def _handle_sighup(self, signum: int, frame: object) -> None:
        logger.warning("SIGHUP: forcing shutdown (kill agent process groups, purge worktrees)")
        self.force_shutdown()
        raise SystemExit(129)

    def _handle_sigint(self, signum: int, frame: object) -> None:
        self._force_count += 1
        if self._force_count >= 2:
            logger.warning("second interrupt: forcing shutdown")
            self.force_shutdown()
            raise SystemExit(130)

        if self.active_pids:
            msg = (
                f"agent-orc: {len(self.active_pids)} agent process(es) still running. "
                "End now and purge worktrees?"
            )
            logger.warning(msg)
            tty = sys.stdin.isatty()
            if tty:
                confirm = self.confirm_fn or _default_confirm
                if not confirm(msg):
                    logger.info("shutdown cancelled; continuing")
                    self._force_count = 0
                    return
            else:
                logger.warning("non-TTY: forcing shutdown")
        self.force_shutdown()
        raise SystemExit(130)

    def force_shutdown(self) -> None:
        self.shutting_down = True
        # Delete OpenCode sessions before kill so the server will not respawn them.
        for ref in list(self.active_opencode_sessions):
            delete_opencode_session(ref.session_id, cwd=ref.cwd, binary=ref.binary)
            self.unregister_opencode_session(ref.session_id)
        self._kill_children()
        for session in list(self.active_worktrees):
            if session.preserve_unfinished and worktree_has_unfinished_work(session):
                touch_resume_meta(session)
                logger.info(
                    "preserving unfinished worktree %s (branch %s)",
                    session.path,
                    session.branch,
                )
            else:
                delete_worktree(session)
            self.unregister_worktree(session)

    def _kill_children(self) -> None:
        """
        Kill tracked provider process groups.

        agy treats SIGINT and SIGTERM as a clean interrupt (result ERROR /
        finished_reason interrupted, exit 1). Send those first for soft_interrupt
        children, wait briefly, then SIGKILL the group so orphans do not linger.
        Other providers get SIGKILL immediately (unchanged).
        """
        soft = [c for c in self.active_children.values() if c.soft_interrupt]
        hard = [c for c in self.active_children.values() if not c.soft_interrupt]

        for child in soft:
            # agy: SIGINT and SIGTERM both cancel (finished_reason interrupted).
            _signal_process_group(child.pid, signal.SIGINT)
            if _pid_alive(child.pid):
                _signal_process_group(child.pid, signal.SIGTERM)

        if soft:
            deadline = time.monotonic() + max(0.0, self.soft_kill_grace_seconds)
            while time.monotonic() < deadline:
                if not any(_pid_alive(c.pid) for c in soft):
                    break
                time.sleep(0.05)

        hard_pids = {c.pid for c in hard}
        for child in soft + hard:
            if child.pid in hard_pids or _pid_alive(child.pid):
                _signal_process_group(child.pid, signal.SIGKILL)
            self.active_pids.discard(child.pid)
            self.active_children.pop(child.pid, None)

        # Any pid registered without a ChildProcessRef (legacy / tests).
        for pid in list(self.active_pids):
            _signal_process_group(pid, signal.SIGKILL)
            self.active_pids.discard(pid)
            self.active_children.pop(pid, None)


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _signal_process_group(pid: int, sig: signal.Signals) -> None:
    try:
        os.killpg(pid, sig)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            os.kill(pid, sig)
        except (ProcessLookupError, PermissionError, OSError):
            pass


def _default_confirm(message: str) -> bool:
    try:
        answer = input(f"{message} [y/N] ").strip().lower()
    except EOFError:
        return True
    return answer in {"y", "yes"}


def purge_worktrees_dir(worktrees_dir: Path, repo_root: Path) -> int:
    if not worktrees_dir.is_dir():
        return 0
    removed = 0
    for child in list(worktrees_dir.iterdir()):
        if child.is_dir():
            branch = worktree_current_branch(child)
            delete_worktree(
                WorktreeSession(
                    path=child,
                    branch=branch if branch.startswith("orc/") else "",
                    repo_root=repo_root,
                )
            )
            removed += 1
        elif child.is_file() and child.name.endswith(RESUME_META_SUFFIX):
            try:
                child.unlink(missing_ok=True)
            except OSError:
                logger.warning("failed to remove orphaned resume metadata %s", child)
    return removed
