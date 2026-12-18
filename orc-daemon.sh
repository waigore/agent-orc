#!/usr/bin/env bash
# Run agent-orc as a background daemon against a target project.
# Requires ORC_REPO_ROOT (absolute or relative path to the project git repo).
#
# Usage:
#   export ORC_REPO_ROOT=/path/to/project
#   ./orc-daemon.sh start [agent-orc args...]
#   ./orc-daemon.sh stop
#   ./orc-daemon.sh status
#   ./orc-daemon.sh restart [agent-orc args...]
#
# Pidfile/log live under the target: $ORC_REPO_ROOT/.orc/
# Stop sends SIGTERM (non-TTY → force cleanup). Never SIGKILL the orchestrator
# first — that orphans provider CLIs.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
AGENT_ORC="${SCRIPT_DIR}/.venv/bin/agent-orc"
STOP_WAIT_SECS="${ORC_STOP_WAIT_SECS:-60}"

usage() {
  sed -n '2,/^set -euo pipefail$/p' "$0" | sed '$d' | sed 's/^# \?//'
  exit "${1:-2}"
}

require_repo_root() {
  if [[ -z "${ORC_REPO_ROOT:-}" ]]; then
    echo "error: ORC_REPO_ROOT is not set" >&2
    echo "  export ORC_REPO_ROOT=/path/to/project" >&2
    exit 2
  fi
  if [[ ! -d "$ORC_REPO_ROOT" ]]; then
    echo "error: ORC_REPO_ROOT is not a directory: $ORC_REPO_ROOT" >&2
    exit 2
  fi
  # Normalize for stable pidfile paths and agent-orc --repo-root.
  ORC_REPO_ROOT="$(cd "$ORC_REPO_ROOT" && pwd)"
  ORC_DIR="${ORC_REPO_ROOT}/.orc"
  PIDFILE="${ORC_DIR}/agent-orc.pid"
  LOG_DIR="${ORC_DIR}/logs"
  DAEMON_LOG="${LOG_DIR}/daemon.out"
}

require_agent_orc() {
  if [[ ! -x "$AGENT_ORC" ]]; then
    echo "error: agent-orc not found at $AGENT_ORC" >&2
    echo "  from ${SCRIPT_DIR}: uv sync" >&2
    exit 2
  fi
}

pid_alive() {
  local pid="$1"
  kill -0 "$pid" 2>/dev/null
}

pid_looks_like_orc() {
  local pid="$1"
  local cmd=""
  if [[ -r "/proc/${pid}/cmdline" ]]; then
    cmd="$(tr '\0' ' ' <"/proc/${pid}/cmdline" || true)"
  else
    cmd="$(ps -p "$pid" -o args= 2>/dev/null || true)"
  fi
  [[ "$cmd" == *agent-orc* || "$cmd" == *agent_orc* ]]
}

read_pid() {
  if [[ ! -f "$PIDFILE" ]]; then
    return 1
  fi
  local pid
  pid="$(tr -d '[:space:]' <"$PIDFILE" || true)"
  if [[ -z "$pid" || ! "$pid" =~ ^[0-9]+$ ]]; then
    echo "error: invalid pidfile $PIDFILE" >&2
    return 1
  fi
  echo "$pid"
}

cmd_status() {
  require_repo_root
  local pid
  if ! pid="$(read_pid)"; then
    echo "stopped (no pidfile)"
    return 1
  fi
  if pid_alive "$pid"; then
    if pid_looks_like_orc "$pid"; then
      echo "running pid=$pid repo=$ORC_REPO_ROOT"
      return 0
    fi
    echo "stale pidfile pid=$pid (process alive but not agent-orc)"
    return 1
  fi
  echo "stopped (stale pidfile pid=$pid)"
  return 1
}

cmd_start() {
  require_repo_root
  require_agent_orc

  mkdir -p "$LOG_DIR"

  local existing
  if existing="$(read_pid 2>/dev/null)"; then
    if pid_alive "$existing" && pid_looks_like_orc "$existing"; then
      echo "error: already running pid=$existing (pidfile $PIDFILE)" >&2
      exit 1
    fi
    rm -f "$PIDFILE"
  fi

  # Background job is agent-orc itself (exec), so the pidfile is accurate.
  # setsid starts a new session with no controlling TTY, so closing the
  # launching terminal does not SIGHUP the orchestrator. nohup alone only
  # ignores SIGHUP and leaves the TTY attached. Without setsid (non-Linux),
  # fall back to nohup.
  if command -v setsid >/dev/null 2>&1; then
    setsid nohup "$AGENT_ORC" --repo-root "$ORC_REPO_ROOT" --yes "$@" </dev/null >>"$DAEMON_LOG" 2>&1 &
  else
    nohup "$AGENT_ORC" --repo-root "$ORC_REPO_ROOT" --yes "$@" </dev/null >>"$DAEMON_LOG" 2>&1 &
  fi
  local pid=$!
  echo "$pid" >"$PIDFILE"
  disown "$pid" 2>/dev/null || true

  sleep 0.2
  if ! pid_alive "$pid"; then
    echo "error: process exited immediately; see $DAEMON_LOG" >&2
    rm -f "$PIDFILE"
    exit 1
  fi

  echo "started pid=$pid"
  echo "  repo=$ORC_REPO_ROOT"
  echo "  log=$DAEMON_LOG"
  echo "  pidfile=$PIDFILE"
}

cmd_stop() {
  require_repo_root

  local pid
  if ! pid="$(read_pid)"; then
    echo "already stopped (no pidfile)"
    return 0
  fi

  if ! pid_alive "$pid"; then
    echo "already stopped (stale pidfile pid=$pid)"
    rm -f "$PIDFILE"
    return 0
  fi

  if ! pid_looks_like_orc "$pid"; then
    echo "error: pid $pid does not look like agent-orc; refusing to signal" >&2
    echo "  remove $PIDFILE manually if it is stale" >&2
    exit 1
  fi

  echo "stopping pid=$pid (SIGTERM)…"
  kill -TERM "$pid" 2>/dev/null || true

  local i
  for ((i = 0; i < STOP_WAIT_SECS; i++)); do
    if ! pid_alive "$pid"; then
      rm -f "$PIDFILE"
      echo "stopped"
      return 0
    fi
    sleep 1
  done

  # SIGHUP also forces cleanup inside agent-orc (exit 129).
  echo "still running after ${STOP_WAIT_SECS}s; sending SIGHUP…"
  kill -HUP "$pid" 2>/dev/null || true
  for ((i = 0; i < 15; i++)); do
    if ! pid_alive "$pid"; then
      rm -f "$PIDFILE"
      echo "stopped"
      return 0
    fi
    sleep 1
  done

  echo "error: pid $pid still alive after SIGTERM+SIGHUP" >&2
  echo "  refusing SIGKILL (would orphan provider CLIs)." >&2
  echo "  inspect: ps -p $pid -o pid,ppid,cmd" >&2
  echo "  log: $DAEMON_LOG" >&2
  exit 1
}

cmd_restart() {
  cmd_stop
  cmd_start "$@"
}

main() {
  if [[ $# -lt 1 ]]; then
    usage 2
  fi
  local cmd="$1"
  shift
  case "$cmd" in
    start) cmd_start "$@" ;;
    stop) cmd_stop ;;
    status) cmd_status ;;
    restart) cmd_restart "$@" ;;
    -h | --help | help) usage 0 ;;
    *)
      echo "error: unknown command: $cmd" >&2
      usage 2
      ;;
  esac
}

main "$@"
