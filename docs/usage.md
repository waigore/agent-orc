# agent-orc usage

## Install

From this repository:

```bash
uv sync --group dev
```

Or install the package (editable or from a published distribution) so `agent-orc` and `orcctl` are on your `PATH`.

Requires `git` and (for shipped example gates / e2e) `gh`. Provider CLIs (`grok` / `hermes` / `opencode` / `agy` / `cmd`) must be on `PATH` when not overridden in the target project’s config. `cursor-agent` is optional (unified Grok Build argv0 after `cursor-agent update --channel grok`).

## Target project

agent-orc is subservient to the project you point at:

| In the target repo | Role |
|--------------------|------|
| `.orc/config.yaml` | Defaults (merge base) |
| `.orc/config.local.yaml` | Local deep-merge override (gitignored in projects) |
| `.agents/skills/<skill>/` | Skill bodies agents must be able to find |
| `.orc/scripts/` (optional) | Gate / issue-list helpers referenced by config |

This package ships **examples only** under [`examples/`](../examples/) — copy them into a project’s `.orc/` (and keep skills in that project). Running agent-orc with cwd = this repo (no `.orc/`) fails by design.

## Run

Always name the target repo (or `cd` there so cwd is that repo):

```bash
uv run agent-orc --repo-root /path/to/project                 # daemon
uv run agent-orc --repo-root /path/to/project --yes           # all enabled; no multi-select
uv run agent-orc --repo-root /path/to/project -n 3 --yes      # each slot × 3, then exit
uv run agent-orc --repo-root /path/to/project \
  --agents issue-workflow-review-agent -n 1
uv run agent-orc --repo-root /path/to/project --dump-config   # print consolidated config, exit
```

| Flag | Meaning |
|------|---------|
| `--repo-root PATH` | Git repository to work in (default: cwd) |
| `--config-dir PATH` | Directory with `config.yaml` (default: `<repo-root>/.orc`) |
| `--dump-config` | Print the consolidated config (`config.yaml` deep-merged with `config.local.yaml`, env-expanded, defaults resolved) as YAML and exit (0) without running anything |
| `--yes` | Skip multi-select; run all enabled agents (leaves and composites) |
| `--agents a,b` | Run only these agent names (composite names do not auto-include their leaf refs) |
| `-n N` | Each parallel slot runs N times (recurring) or N successful cron fires (schedule-only), then exit (omit = daemon). For a composite, one run/fire is one full chain pass |
| `--purge-worktrees` | Purge existing worktrees (plus their `orc/*` branches and orphaned `.orc-resume.json` sidecars) under `worktrees_dir` on startup before running the supervisor |
| `--no-resume` | Do not resume leftover unfinished worktrees during this run (leaves existing worktrees untouched and creates fresh checkouts) |

Both `--purge-worktrees` and `--no-resume` can also be passed through `./orc-daemon.sh start` or `restart`. `--dump-config` exits before any logging or worktree purging.

Startup multi-select (TTY, no `--yes`/`--agents`) defaults to every enabled agent checked.

## Control CLI (`orcctl`)

`orcctl` is a fast, stdlib-only client for the local control API that the supervisor exposes while it runs. Global flags are accepted before or after the subcommand: `--repo-root PATH` (default cwd), `--config-dir PATH` (default `<repo-root>/.orc`), `--json`, and `--timeout SECONDS` (default `10`).

```bash
uv run orcctl --repo-root /path/to/project status
uv run orcctl --repo-root /path/to/project slots --agent planner --state running
uv run orcctl --repo-root /path/to/project runs --since 24h --limit 20
uv run orcctl --repo-root /path/to/project stats --agent planner
uv run orcctl --repo-root /path/to/project logs <run_id> --tail 200
uv run orcctl --repo-root /path/to/project logs <run_id> --follow
uv run orcctl --repo-root /path/to/project events --topics run.start,run.end
uv run orcctl --repo-root /path/to/project worktrees
uv run orcctl --repo-root /path/to/project config show
uv run orcctl --repo-root /path/to/project housekeeping run
```

| Command | Live / offline | Notes |
|---------|----------------|-------|
| `status` | live only | daemon pid/version/uptime, slot counts, active runs, last housekeeping |
| `slots [--agent] [--state]` | live only | live slot state (`starting`, `gating`, `claiming`, `running`, `cooldown`, `backoff`, `waiting_schedule`, `paused`, `draining`, `stopped`) |
| `worktrees` | live or offline | active flags, issue, dirty/untracked counts, commits ahead, age |
| `runs [--agent] [--status] [--issue] [--since] [--limit N]` | live or offline | newest first; `--since` takes ISO or relative `30m`/`24h`/`7d` |
| `stats [--agent] [--since]` | live or offline | joins `runs.jsonl` and `usage.jsonl` |
| `logs <run_id> [--tail N] [--offset B] [--limit B] [--follow]` | live, offline, or live-only with `--follow` | default `--tail 200`; `--follow` streams events |
| `events [--topics a,b] [--limit N]` | live only | NDJSON events in `--json`; keepalive comments every 15s |
| `config show` | live or offline | effective config (YAML in plain mode, JSON object with `overrides`) |
| `housekeeping run` | live or offline | prune expired logs and compact `runs.jsonl` now |

- **Exit codes**: `0` success, `1` runtime/HTTP/timeout error, `2` usage or config error, `3` conflict (`409`), `4` daemon not running/unreachable.
- **`--json`**: always emits valid JSON on stdout with `"schema_version": 1` and `"ok": true|false`; streaming commands (`events`, `logs --follow`) emit one JSON object per line. Stderr stays clean in `--json` mode. Without `--json`, plain text goes to stdout and errors to stderr, with no ANSI color codes.
- **Offline fallback**: when no daemon is listening, `runs`, `stats`, `logs` (non-following), `worktrees`, `config show`, and `housekeeping run` read `runs.jsonl`/`usage.jsonl` and the logs directory directly from disk and mark their JSON output `"offline": true`.
- **Discovery & auth**: the daemon writes `<config_dir>/daemon.json` atomically (0600) with `schema_version`, `pid`, `host`, `port`, `token`, `repo_root`, `config_dir`, `logs_dir`, `started_at`, and `version`. The token (`secrets.token_urlsafe(32)`) is never logged or returned by the API; every `/v1/*` request needs `Authorization: Bearer <token>`. The control server binds loopback only (`127.0.0.1`, `::1`, or `localhost`) and defaults to an automatic free port (`control_port: 0`). Startup removes `daemon.json` only when its recorded `pid` is the exiting process; a finite `-n` run does not overwrite the discovery file of another live, healthy daemon.

## Background daemon

From this checkout, [`orc-daemon.sh`](../orc-daemon.sh) backgrounds agent-orc against a target project. **`ORC_REPO_ROOT` is required** (no default). The script uses `.venv/bin/agent-orc` (run `uv sync` first), always passes `--yes`, and stores state under the target: `.orc/agent-orc.pid` and `.orc/logs/daemon.out`. The daemon starts in its own session (`setsid`) with stdin on `/dev/null`, so closing the launching terminal does not hang up the orchestrator.

```bash
export ORC_REPO_ROOT=/path/to/project
./orc-daemon.sh start                 # optional extra agent-orc args after start
./orc-daemon.sh status
./orc-daemon.sh stop                  # SIGTERM, then SIGHUP if still alive
./orc-daemon.sh restart
```

`stop` never sends SIGKILL to the orchestrator (that would skip cleanup and orphan provider CLIs). Wait budget defaults to 60s (`ORC_STOP_WAIT_SECS`). See [Shutdown](#shutdown) for what SIGTERM / SIGHUP do inside agent-orc.

## Lifecycle

Per **leaf** slot (in parallel, staggered by 5s): gate → optional issue claim → pull → resume an unfinished worktree for that slot or create one → agent CLI → release claim → keep the worktree when it still has unfinished work, otherwise delete it → cooldown → repeat. `parallel_run` defaults to 1. Cooldown and gate backoff are per slot (defaults 10s, then 10→20→40→60s). Gate misses and claim misses do not count toward `-n`.

Per **composite** slot: composite gate (miss → backoff, no `-n`) → for each step in order: step gate/claim miss → skip; else resume or create that step’s worktree → run → keep unfinished work or delete the worktree → step cooldown → next step (failures continue) → composite cooldown → count one `-n` pass. Composites run as their own slots alongside other agents.

Per **schedule-only** slot (agent listed under `schedules:`): if that slot still has an unfinished worktree, resume it at daemon start; otherwise poll cron in `orchestrator.timezone` (default `Asia/Hong_Kong`) → on a due minute, one leaf run or chain pass → skip missed ticks if the run overruns → wait for the next match. No cooldown loop. The sample planner uses `schedules.hourly-planner` (`0 * * * *`).

Worktrees and logs live **under the target project** (typically `.orc/worktrees/`, `.orc/logs/`). `preserve_unfinished_work` defaults to **true**: unfinished checkouts stay on disk (with a sidecar `.orc-resume.json` recording the assigned issue and `updated_at` timestamp) after a non-zero exit or forced shutdown so the next daemon start can continue extensive edits. Clean exit-`0` runs delete their worktrees by default (set `preserve_on_exit_zero: true` to keep dirty/unpushed checkouts even on exit `0`). A clean worktree whose commits are already on a remote is deleted, including its `orc/…` branch. Use `preserve_ignore_patterns` (e.g. `["*.uid", ".godot/**"]`) to exclude generated debris from preservation checks and worktree fingerprinting. To prevent stale-worktree loops, agent-orc discards a leftover worktree when its recorded issue is no longer eligible in `issues.command`, when a resumed run exits `0` with no worktree changes, or when its age exceeds `resume_max_age_seconds` (default `86400`, `0` disables expiry). Use `--purge-worktrees` to clear leftovers on startup, `--no-resume` to skip resuming for a run, or set `preserve_unfinished_work: false` to restore always-delete cleanup.

## Shutdown

Ctrl-C / SIGTERM with running agents: warn and confirm (TTY). Confirm or second Ctrl-C / non-TTY: delete tracked OpenCode sessions (`opencode session delete <id>`), kill agent process groups, and delete tracked worktrees. A worktree that still has unfinished work is kept when `preserve_unfinished_work` is true (the default). Exit code **130**. **SIGHUP** (terminal/SSH hangup) always forces the same cleanup with no confirm (exit **129**) — provider CLIs run in their own session, so an unreaped hangup would leave them as PPID-1 orphans. OpenCode runs are started with a bound `--session` id so a restarted OpenCode server cannot respawn a killed agent. For **agy** and **cmd**, kill is soft-first: SIGINT then SIGTERM (`agy` cancels with `finished_reason: interrupted`; `cmd` exits 130 cleanly), a short grace, then SIGKILL on the process group. The next daemon start resumes any kept unfinished worktree for that slot.

Startup/config errors: exit **2**. Otherwise **0**, or **1** if a skill loop raised.

## Logs

Under the target project’s `.orc/logs/`: `orchestrator.log` and `.orc/logs/<agent>/run-<parallel-id>-<timestamp>.log`. `orchestrator.log` rotates daily at midnight UTC and keeps backups according to `orchestrator.log_retention_days` (default 5; `0` keeps all rotated backups).

Housekeeping runs at supervisor startup and then every `housekeeping_interval_seconds` (default 1 hour; `0` disables the timer). It deletes expired `run-*.log` files, their `.hermes-usage.json` sidecars, and stale rotated `orchestrator.log.*` backups; atomically compacts expired rows out of `.orc/logs/runs.jsonl`; skips logs belonging to active runs; and never modifies `.orc/logs/usage.jsonl`.

Finished runs append one summary row to `.orc/logs/runs.jsonl` (run id, agent, composite, schedule, provider, skill, issue, status, exit code, timestamps, duration, workdir, branch, log path, preservation flags, iterations, pid, usage summary). The ledger is readable when the daemon is stopped and drives `orcctl runs` and `stats` offline.

## Token usage ledger

Complete agent sessions append one JSON line to `.orc/logs/usage.jsonl` (path = `{orchestrator.logs_dir}/usage.jsonl`). Each row is an estimate normalized from the provider CLI (grok/cursor-agent headless JSON, Hermes `--usage-file`, OpenCode `session export` before session delete). Fields include `ts`, `agent`, `parallel_id`, `issue`, `provider`, token counts, optional `cost_usd`, and `log`.

Only **complete** runs are recorded (CLI exit 0 and usable token fields). Interrupted or incomplete sessions are treated as overhead and skipped. Grok/cursor-agent runs get `--output-format json` injected when missing so spend fields appear (run logs for those providers become JSON). Hermes gets `--usage-file` injected when missing. Tabulate with `jq`, e.g. `jq -s 'group_by(.agent) | map({agent: .[0].agent, total: map(.total_tokens // 0) | add})' .orc/logs/usage.jsonl`.

## Tests

```bash
uv run pytest -m "not e2e"
uv run pytest -m "not e2e" && uv run pytest -m e2e
```

E2e creates a `[orc-e2e]` GitHub issue on a **target project** and expects `status:accepted`. Set `ORC_E2E_REPO_ROOT` to that project (must have `.orc/config.yaml`). Needs `gh` auth and real provider CLIs. Run only when explicitly requested.

Usage smoke (`tests/e2e/test_usage_smoke.py`): one trivial prompt per installed provider CLI (`grok`/`cursor-agent`, `hermes`, `opencode`); asserts a row lands in `usage.jsonl`. Missing CLI → skip; installed but empty usage → fail.

## Manual smoke

1. In a project that has skills + `.orc/`: copy [`examples/config.local.example.yaml`](../examples/config.local.example.yaml) → `.orc/config.local.yaml` if needed; point one agent at a real CLI.
2. `uv run agent-orc --repo-root /path/to/project -n 1 --agents issue-workflow-review-agent`
3. Confirm a worktree under the project’s `.orc/worktrees/` during the run. After a clean finished run it is gone; unfinished edits stay for the next start.
4. Ctrl-C mid-run → confirm → processes stop; unfinished worktrees stay when `preserve_unfinished_work` is true.
