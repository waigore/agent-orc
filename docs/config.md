# agent-orc config

## Files (target project)

| Path | Role |
|------|------|
| `<repo>/.orc/config.yaml` | Project defaults (merge base) |
| `<repo>/.orc/config.local.yaml` | Deep-merge override (typically gitignored) |
| [`examples/config.yaml`](../examples/config.yaml) | Sample defaults shipped with this package |
| [`examples/config.local.example.yaml`](../examples/config.local.example.yaml) | Sample local overrides |

Load order: `config.yaml`, then deep-merge `config.local.yaml` if present. Nested maps merge; leaves in local win. After merge, every string leaf is expanded for environment placeholders (see below).

Run `agent-orc --dump-config` (optionally with `--repo-root` / `--config-dir`) to print the consolidated result of that pipeline — merged, env-expanded, defaults resolved — as YAML and exit without starting the supervisor.

agent-orc never loads config from its own install directory. Point `--repo-root` (or cwd) at the project; optional `--config-dir` overrides `<repo>/.orc`.

## Environment substitution

Any string leaf in the merged config may use `${VAR}` or `${VAR:-default}` (no bare `$VAR`). Expansion runs once after deep-merge, before parsing.

- Unset `${VAR}` with no `:-` default → config load fails with `ConfigError` naming the variable.
- `${VAR:-default}` uses `default` when the variable is unset.
- Literals need no environment variables.
- Provider tokens `{prompt}`, `{workdir}`, `{skill}` and agent prompt tokens `{parallel_id}`, `{issue}` are filled when a run starts. Env expansion leaves them unchanged.

Primary use case: provider `--model` strings (and other argv/path/prompt values) from the environment via `.orc/config.local.yaml`. Keep secrets and machine-specific values in the environment or local config.

## Orchestrator keys

- `cooldown_seconds` (default **10**): pause after a real agent run. `0` skips the pause.
- `gate_backoff_initial_seconds` (optional): first gate-miss delay. Later misses double it. When the merged config omits it, it equals the merged `cooldown_seconds`. `0` stays `0` on every miss, so the cap does not apply and the gate runs again immediately.
- `gate_backoff_max_seconds` (default **60**): cap for that doubling.
- `stagger_seconds` (default **5**): delay between slot starts.
- `schedule_poll_seconds` (default **5**): how often schedule loops re-check cron due times.
- `timezone` (default **`Asia/Hong_Kong`**): IANA timezone name used for every entry under `schedules:` (not the host local zone). Invalid names fail config load.
- `worktrees_dir` / `logs_dir`: relative to **repo root** (the target project).
- `pull_before_run` / `default_branch`: `git pull` before each worktree.
- `max_continuations` (default **4**, integer `>= 0`): how many times a `cmd` / `commandcode` run restarts in the same worktree after exiting with code `8` (`EXIT_MAX_TURNS_REACHED`). Total iterations = `1 + max_continuations` (default `5`). `0` disables continuations.
- `max_no_progress_continuations` (default **2**, integer `>= 0`): bail out early when this many consecutive exit-`8` iterations leave the worktree fingerprint (`HEAD`, `git diff HEAD`, and non-ignored untracked file contents) unchanged. `0` disables the check.
- `preserve_unfinished_work` (default **true**): keep a slot worktree that still has uncommitted files or commits that are not on a remote (or, with no remotes, commits ahead of the orchestrator checkout) when the run exits non-zero or is interrupted by shutdown. Clean exit-`0` runs delete the worktree unless `preserve_on_exit_zero: true`. Stale leftovers are dropped automatically when the recorded issue is no longer eligible, when a resumed run exits `0` with no worktree changes, or when the worktree exceeds `resume_max_age_seconds`. Set `false` to delete every worktree after the run or a forced shutdown.
- `preserve_on_exit_zero` (default **false**): opt-in boolean to also keep dirty/unpushed worktrees when the provider CLI exits `0` (for providers that stop early without returning a non-zero exit code).
- `preserve_ignore_patterns` (default **`[]`**, list of non-empty glob strings): filename or repo-relative path patterns (e.g. `["*.uid", ".godot/**"]`) ignored when checking worktree dirtiness and computing worktree fingerprints. Useful for tool-generated debris (like stray Godot `.uid` files) that should not be gitignored yet should not keep a worktree alive or count as progress.
- `resume_max_age_seconds` (default **86400**, number `>= 0`): maximum age in seconds since a preserved worktree's last recorded activity (`updated_at` in `.orc-resume.json`, falling back to the directory timestamp or mtime) before it is discarded instead of resumed. `0` disables age expiry.
- `control_enabled` (default **true**): start the local control HTTP server while the supervisor runs. Set `false` to disable the API and discovery file entirely.
- `control_host` (default **`127.0.0.1`**): loopback host for the control server. Only `127.0.0.1`, `::1`, or `localhost` are accepted; any other value fails config load with `ConfigError` so the server cannot be exposed over the network.
- `control_port` (default **0**): control server port. `0` picks an automatic free port so multiple projects never collide; must be an integer between `0` and `65535` (booleans rejected).
- `log_retention_days` (default **5**, integer `>= 0`): expire run logs, `.hermes-usage.json` sidecars, rotated `orchestrator.log.*` backups, and old `runs.jsonl` rows older than this many days. `0` disables pruning and compaction and keeps all rotated orchestrator backups.
- `housekeeping_interval_seconds` (default **3600**, finite number `>= 0`): how often periodic housekeeping runs after the startup pass. `0` disables the background timer while keeping the startup and manual (`orcctl housekeeping run` / `POST /v1/housekeeping/run`) runs.

## Providers

Named command templates with `{prompt}`, `{workdir}`, `{skill}`. The orchestrator also sets process `cwd` to the worktree.

Shipped example defaults (see [`examples/config.yaml`](../examples/config.yaml)):

| Provider | Binary | Headless + workdir |
|----------|--------|--------------------|
| grok | `grok` ([headless](https://docs.x.ai/build/cli/headless-scripting)) | `-p {prompt} --cwd {workdir} --always-approve` |
| cursor | `cursor-agent` (optional; same unified CLI after `cursor-agent update --channel grok`) | same argv shape as `grok` |
| hermes | `hermes` ([CLI](https://hermes-agent.nousresearch.com/docs/reference/cli-commands)) | `-z {prompt} --yolo --in {workdir} -s {skill}` (also process cwd; do not pass Hermes `-w`/`--worktree`) |
| agy | `agy` (Antigravity CLI) | `-p {prompt} --dangerously-skip-permissions` (workdir via process cwd **and** `$PWD`; no `--cwd` flag) |
| cmd | `cmd` ([Command Code](https://commandcode.ai/docs)) | `-p {prompt} --yolo --no-session --skip-onboarding --no-auto-update --max-turns 200` (workdir via process cwd **and** `$PWD`; no `--cwd` flag) |
| opencode | `opencode` | `run --auto {prompt}` (workdir via process cwd **and** `$PWD`; OpenCode reads `$PWD`, not only `getcwd()`; no `--dir` on local v2.1.x) |
| opencode-qwen38-max | `opencode` | `run --auto --model opencode-go/qwen3.8-max {prompt}` ([OpenCode Go](https://opencode.ai/docs/go/)) |
| opencode-deepseek-v41-flash | `opencode` | `run --auto --model opencode-go/deepseek-v4.1-flash {prompt}` |

Do not pass unified Grok Build `-w`/`--worktree`: agent-orc owns worktrees. Prefer `providers.grok`; keep `providers.cursor` only as a transition alias for hosts still invoking `cursor-agent`.

Hermes: project skills under `.hermes/skills/` and `.agents/skills/` are trust-gated. Before every Hermes agent run, agent-orc runs `hermes skills trust` on the worktree and the target `--repo-root` (failures are logged; the run continues). agent-orc does not bind or delete Hermes sessions for `-z` oneshots. For usage capture, agent-orc injects `--usage-file` when missing.

OpenCode providers: agent-orc injects `--session <id>` when missing, exports the session for token totals on a successful exit, then runs `opencode session delete <id>` when the run ends or on forced shutdown (before process kill — kill alone is not enough; the OpenCode server can respawn killed sessions).

Grok / cursor-agent: when `--output-format` is missing, agent-orc injects `--output-format json` so headless spend fields can be parsed into `.orc/logs/usage.jsonl` (complete sessions only; see [`usage.md`](usage.md)).

agy: headless `-p` / `--print` plus `--dangerously-skip-permissions` for unattended tool use (same role as grok `--always-approve` / hermes `--yolo` / opencode `--auto`). On forced shutdown, agent-orc soft-interrupts agy process groups with **SIGINT** then **SIGTERM** (agy's documented cancel path: result `ERROR` / `finished_reason: interrupted`), waits briefly, then **SIGKILL** the group. Other providers still get SIGKILL immediately.

cmd: Command Code headless `-p` / `--print` plus `--yolo` for unattended auto permissions, `--no-session` (in-memory only, no persisted `.jsonl` transcript), `--skip-onboarding`, and `--no-auto-update`. Matches both `cmd` and `commandcode` binary names (including `cmd.*` / `commandcode.*`). When `--max-turns` is missing, agent-orc injects `--max-turns 200`. If `cmd` / `commandcode` exits with code `8` (`EXIT_MAX_TURNS_REACHED`), agent-orc restarts it in the same worktree with a continuation prompt (up to `1 + max_continuations` total iterations; default `5`), stopping early after `max_no_progress_continuations` (default `2`) consecutive iterations with no worktree change. On forced shutdown, agent-orc soft-interrupts `cmd` / `commandcode` process groups with **SIGINT** (exits cleanly with code 130) then **SIGTERM**, waits briefly, then **SIGKILL** the group as a fallback.

Example agent→provider mapping: planner → `opencode-qwen38-max`; verify → `opencode-deepseek-v41-flash`; other sample agents → `grok`.

## Schedules

Optional top-level `schedules:` map. Each entry has:

| Key | Meaning |
|-----|---------|
| `cron` | 5-field cron (`minute hour dom month dow`), evaluated in **`orchestrator.timezone`** |
| `agents` | Non-empty list of agent names defined under `agents:` |

Timezone is orchestrator-wide (default `Asia/Hong_Kong`), so the same cron wall times fire on every host regardless of the machine’s local zone. Any agent named in at least one schedule is **schedule-only**: it does not run a cooldown loop. The supervisor polls about every `schedule_poll_seconds`; when the current minute matches the cron and that minute has not already been consumed, it attempts **one** run (or one chain pass). Gates, issues, and `parallel_run` still apply. A gate/claim miss consumes the tick and waits for the next cron match (no gate backoff spin). If a run overruns into later matching minutes, those ticks are skipped (no catch-up). The same agent may appear in multiple schedules (separate loops). `-n N` means N successful fires per schedule slot.

Example (shipped sample):

```yaml
orchestrator:
  timezone: Asia/Hong_Kong
schedules:
  hourly-planner:
    cron: "0 * * * *"
    agents:
      - project-planner-agent
```

## Agents

Two shapes under `agents:`:

1. **Leaf** — `skill`, `provider`, `enabled`, `prompt`, optional `gate.command`, optional `parallel_run`, optional `issues.command`, and optional timing.
2. **Composite (chain)** — `enabled`, non-empty `chain:`, optional `gate.command`, optional `parallel_run`, and optional timing. Must **not** set `skill`, `provider`, `prompt`, or `issues`.

Each timing and continuation key falls back to the orchestrator value on its own:

| Key | Fallback |
|-----|----------|
| `cooldown_seconds` | `orchestrator.cooldown_seconds` |
| `gate_backoff_initial_seconds` | `orchestrator.gate_backoff_initial_seconds` |
| `gate_backoff_max_seconds` | `orchestrator.gate_backoff_max_seconds` |
| `max_continuations` | `orchestrator.max_continuations` |
| `max_no_progress_continuations` | `orchestrator.max_no_progress_continuations` |
| `preserve_unfinished_work` | `orchestrator.preserve_unfinished_work` |
| `preserve_on_exit_zero` | `orchestrator.preserve_on_exit_zero` |
| `preserve_ignore_patterns` | `orchestrator.preserve_ignore_patterns` |
| `resume_max_age_seconds` | `orchestrator.resume_max_age_seconds` |

Timing values (including `resume_max_age_seconds`) are numbers `>= 0`; `max_continuations` and `max_no_progress_continuations` are integers `>= 0` (applies to `cmd` / `commandcode` leaf agents and chain steps). `preserve_unfinished_work` and `preserve_on_exit_zero` are booleans. `preserve_ignore_patterns` is a list of non-empty glob strings. Setting one key does not change the others.

**Skills:** `skill` names must resolve in the **target project** (typically `.agents/skills/<skill>/` with native facades). agent-orc does not ship those skills.

**Gate:** exit code **0** = pass (run agent); non-zero = miss. Omit `gate` → always pass. Stdout ignored. Composites and leaf steps may each have a gate (see chains below).

**parallel_run:** integer **>= 1**. Omitted means **1** (one loop, no issue claim on leaves). Above 1, that many slots run. Each slot keeps its own cooldown and gate backoff. `-n` counts per slot (one full chain pass for composites).

**preserve_unfinished_work:** optional boolean. Omitted means the orchestrator value (default **true**). When true, a worktree with uncommitted files or commits that are not on a remote is kept after a non-zero exit or a forced shutdown (clean exit-`0` runs delete the worktree unless `preserve_on_exit_zero: true`). The next run of that same slot resumes the checkout with a continuation prompt, and restores the issue recorded for that worktree when that issue is still returned as eligible by `issues.command`. If the recorded issue is no longer eligible (for example closed or relabeled), the stale worktree is discarded and the slot claims a fresh candidate (or skips). If `issues.command` fails, the worktree is kept untouched. A resumed run that exits `0` without changing the worktree fingerprint is also discarded instead of looping. A schedule slot resumes a valid leftover worktree at daemon start instead of waiting for the next cron tick. Set `false` on a leaf or chain step to always delete that slot’s worktree.

**preserve_on_exit_zero:** optional boolean. Omitted means the orchestrator value (default **false**). Set `true` to also preserve dirty or unpushed worktrees when the provider CLI exits `0`.

**preserve_ignore_patterns:** optional list of non-empty glob strings. Omitted means the orchestrator value (default **`[]`**). Patterns without `/` (such as `*.uid`) match either the basename or full relative path; patterns with `/` (such as `**/*.uid`, `scenes/*.uid`, `.godot/**`, `.godot/`) match the full repo-relative path. Matching files are ignored by worktree dirtiness checks (preservation and forced shutdown) and by worktree fingerprinting (`cmd` no-progress bailouts and resumed no-progress cleanup). Setting `[]` on an agent overrides a non-empty orchestrator list.

**resume_max_age_seconds:** optional number `>= 0`. Omitted means the orchestrator value (default **86400**, 24 hours). Leftover worktrees older than this age since their last recorded activity are discarded instead of resumed. `updated_at` in `.orc-resume.json` is refreshed on creation, forced shutdown, and resumed runs that make changes (not on no-progress restarts). Set `0` to disable expiry.

**issues.command:** optional on **leaves** (and chain steps). Prints a JSON array of objects with `number`, the same shape as `gh issue list --json number`. Each object may also carry `sub_issues`: its direct GitHub sub-issues as `[{"number": N, "state": "OPEN"|"CLOSED"}]` (state is case-insensitive). An issue with no or empty `sub_issues` is a leaf. A parent with any open sub-issue is dropped from the candidates; a parent whose sub-issues are all closed stays eligible (only direct children are checked). Sibling leaves remain claimable by different slots in parallel. Each keep/drop decision for a parent or a listed sub-issue, and each claim or ownership skip for them, is logged with its reason. For standalone leaves, used only when `parallel_run` > 1. After the gate passes, the slot claims the **first free eligible number in that list order** that no slot in this process owns. No free number is a claim miss: same backoff as a gate miss, no worktree, and it does not count toward `-n`. The map lives in memory for this process only. Prompt placeholders `{parallel_id}` and `{issue}` are always filled (`issue` is `none` when nothing was claimed).

### Chains (composites)

A composite is a selectable agent that runs an ordered list of **leaf** steps in one slot. It can run side by side with other leaves or composites.

`chain` entries are either:

- a **name ref** to an existing leaf under `agents:` (copies that leaf’s skill/provider/prompt/gate/issues/timing into a separate step instance), or
- an **inline** leaf mapping (`skill`, `provider`, `prompt`, optional gate/issues/timing). Inline steps must not set `enabled`, `parallel_run`, or `chain`.

Named leaves may also run standalone. The same leaf listed alone and inside a chain yields **separate instances** (no shared runtime). Leaf `enabled` only affects standalone selection; refs still resolve when the leaf is disabled. Nested chains (ref to another composite) are rejected.

Per composite slot iteration:

1. Composite gate — miss → backoff (does not count toward `-n`).
2. For each step in order: step gate miss or issue claim miss → **skip** that step and continue; otherwise resume that step’s unfinished worktree or create a new one → run → keep the worktree when it still has unfinished work and `preserve_unfinished_work` is true, otherwise delete it. Step failure keeps going. After a step that ran, apply that step’s cooldown.
3. After all steps: apply the composite’s cooldown, then count **one** `-n` pass (even if every step was skipped or failed).

Composites must not set `issues` at the chain level; only steps claim issues. When a step has `issues`, it claims whenever present (including inside a `parallel_run: 1` composite).

Example:

```yaml
agents:
  issue-workflow-review-agent:
    skill: issue-workflow-review-agent
    provider: grok
    enabled: true
    prompt: |
      ...
  review-then-refine:
    enabled: true
    cooldown_seconds: 60
    chain:
      - issue-workflow-review-agent
      - skill: issue-workflow-refine-agent
        provider: grok
        prompt: |
          Run refine unattended.
```

Example workflow agents call [`.orc/scripts/list-status-issues.sh`](../examples/scripts/list-status-issues.sh) (copy into the project) so candidates are ordered by priority, then type, then wave, then number, with each issue's `sub_issues` fetched via `gh api graphql`. That list is only a parallel lock; agents discovering with `Assigned issue: none` still judge per the project’s dispatch docs. See [project integration](project-integration.md).

Example gate (open issues that include the status label):

```yaml
gate:
  command:
    - sh
    - -c
    - test "$(gh issue list --state open --label status:pending-review --limit 1 --json number)" != "[]"
```

## Local overrides

In a project, prefer editing `.orc/config.local.yaml` only so shared `config.yaml` stays sync-friendly with templates.
