# agent-orc architecture

## Role

agent-orc is an **independent orchestrator**: install once, point at any git repo with `.orc/config.*.yaml` and project-local skills. It does not embed or execute against its own skill catalog.

## Layers

1. **CLI** (`cli.py`): argparse, `--repo-root` / `--config-dir`, config load, multi-select, asyncio entry.
2. **Supervisor** (`supervisor.py`): one asyncio task per parallel slot; stagger, gate, optional issue claim, pull, resume or create a worktree, run, keep unfinished work or delete the worktree, cooldown; cron schedule loops for agents listed under `schedules:`, with an immediate resume when a schedule slot still has unfinished work. Tracks live slot/run state in `DaemonState`, writes the `daemon.json` discovery file, starts the authenticated loopback control API, records finished runs to `runs.jsonl`, and runs housekeeping at startup plus on `housekeeping_interval_seconds`.
3. **Schedule** (`schedule.py`): cron match helpers in `orchestrator.timezone` (default `Asia/Hong_Kong`) for schedule-only slots.
4. **Gate** (`gate.py`): optional subprocess; exit 0 to proceed (cwd = target repo root).
5. **Assignment** (`assignment.py`): `{parallel_id}` / `{issue}` in the prompt, and the in-memory issue map.
6. **Worktree** (`worktree.py`): create/delete isolated checkouts under the target repo; pull on orchestrator root; detect unfinished edits, find a slot’s resumable checkout, and inspect worktrees (`inspect_worktrees`) for the control API and CLI.
7. **Crew bridge** (`crew/`): CrewAI Agent/Task/Crew + `ProviderCliTool`; default path invokes the tool directly (no LLM) so CLI cost is the agent run itself. Optional `use_crew_kickoff` for future LLM-driven use.
8. **Providers** (`providers/`): render configured argv templates; inject usage-capture flags (grok JSON output, Hermes usage-file, OpenCode session bind/export/delete).
9. **Usage** (`usage.py`): normalize provider token estimates; append complete sessions to `{logs_dir}/usage.jsonl`; attach the row on `skill.end` when recorded.
10. **State, ledger, discovery** (`state.py`): `SlotState` / `RunRecord` / `DaemonState` in-memory views, `runs.jsonl` append/read helpers, `compute_stats` joining runs and usage, and atomic 0600 `daemon.json` read/write/remove-if-owned helpers.
11. **Housekeeping** (`housekeeping.py`): retention-based cleanup of run logs, Hermes usage sidecars, rotated orchestrator backups, and atomic `runs.jsonl` compaction that skips active logs and never touches `usage.jsonl`.
12. **Control API** (`api.py`): `aiohttp.web` server bound to loopback only with bearer-token auth (`hmac.compare_digest`); read-only `/v1/*` endpoints for health, slots, worktrees, runs, run details, log slices/follow, stats, SSE events, effective config, plus `POST /v1/housekeeping/run`; log reads are confined to `logs_dir`.
13. **Control client & CLI** (`client.py`, `ctl_cli.py`): stdlib-only `orcctl` with global flags, plain text/JSON output, exit codes `0`/`1`/`2`/`3`/`4`, and offline disk fallback for runs, stats, non-following logs, worktrees, config display, and manual housekeeping.
14. **Messaging** (`messaging.py`): sync `publish` / `subscribe` plus queue-backed `subscribe_async` for SSE; envelopes carry `seq`, `ts`, `topic`, `payload`; emits `skill.start`, `skill.end`, `slot.state`, `run.start`, `run.end`, and `housekeeping.done`.
15. **Shutdown** (`shutdown.py`): SIGINT/SIGTERM confirm; SIGHUP always forces; delete tracked OpenCode sessions, soft-interrupt agy/cmd (SIGINT/SIGTERM then SIGKILL), SIGKILL other process groups, delete finished worktrees, and keep unfinished worktrees when `preserve_unfinished_work` is true.
16. **github_gh** (`github_gh.py`): thin `gh` wrapper for e2e (not used by the daemon loop).

## Parallelism

Selected agents (leaves and composites) run concurrently. Agents named under `schedules:` get schedule loops instead of cooldown loops; other selected agents keep recurring loops. Each agent starts `parallel_run` loops (default **1**). Loops are staggered. Within one **leaf** loop: at most one agent process. Gate misses never start a worktree or CLI.

A **composite** slot runs its `chain` steps **sequentially** in that same slot (each step gets its own worktree). Other selected agents still run in parallel with that composite slot.

When a leaf has `parallel_run` greater than 1 and `issues.command` is set, a loop claims the first free issue in the command's list order after the gate passes. Before claiming, `assignment.eligible_issues` builds a parent/sub-issue graph from the optional `sub_issues` field and drops parents with any open direct sub-issue, logging each parent and sub-issue decision with its reason. Chain steps claim whenever they have `issues` (even under a `parallel_run: 1` composite); a step claim miss skips that step and continues. One in-memory map covers the whole daemon, so an issue has at most one owner. The map is not saved. A leaf claim miss uses the same backoff as a gate miss and does not count toward `-n`. Ownership is released when that run ends, including failure. A new process starts with an empty map.

`{parallel_id}` (stable slot number, from 1) and `{issue}` (`none` when unassigned) are filled in that run's prompt. Without `issues.command`, extra slots still run, with ids only. Cooldown and gate backoff apply separately to each slot.

## Extensibility

- New provider: add template under `providers:` in the **project** config (and optional module stub here).
- New skill agent: add under `agents:` in the project config; the skill body must exist in that project.
- Future bus: replace no-ops in `messaging.py`; supervisor already publishes `skill.start` / `skill.end`.
