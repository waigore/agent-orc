---
name: capture-requirements
description: |-
  Interactively capture an agent-orc feature requirement across functional,
  non-functional (latency, disk/memory/retention, multi-repo isolation,
  compatibility), CLI/UX, architectural, and algorithmic/schematic dimensions;
  flag gaps; confirm the pack; then file a container issue plus linked
  sub-issues via file-github-issue (help wanted+enhancement or question by
  ambiguity). Use proactively when a feature request is large, multi-system, or
  ambiguous; when the user asks to capture/spec/elicit requirements; or when
  light file-github-issue intake is not enough. Prefer file-github-issue alone
  for small clear one-shot asks.

  Examples:
    - "add a localhost daemon control API and CLI" → interview → pack → confirm → container+subs
    - vague multi-module feature → agent routes here instead of light filing
    - "capture requirements for X" → this skill end-to-end
---

# Capture requirements

One **feature theme** per run with the **owner in chat**. Deliverable:
confirmed requirement pack + GitHub **container issue** and **sub-issues**
(or one issue if a single shippable slice). Do **not** implement, open a PR,
or edit docs here.

Filing mechanics → [`file-github-issue`](../file-github-issue/SKILL.md).

## Sources

| Source | Role |
|--------|------|
| Owner chat | Intent; confirm pack + docs follow-up note |
| [`docs/usage.md`](../../../docs/usage.md) | CLI flags, lifecycle, logs, and daemon behavior |
| [`docs/config.md`](../../../docs/config.md) | Config merge, env expansion, and keys |
| [`docs/architecture.md`](../../../docs/architecture.md) | Module boundaries and runtime design |
| [`AGENTS.md`](../../../AGENTS.md) | Repo rules and layout |
| Codebase (skim) | Propose components/sequences; flag conflicts |
| [`references/requirement-pack.md`](references/requirement-pack.md) | Capture shape shown to owner |
| [`references/container-template.md`](references/container-template.md) | Parent issue body |
| [`references/filing.md`](references/filing.md) | Split + sub-issue link |
| Feature/bug templates | Via file-github-issue `references/` |
| [`../_shared/plain-english.md`](../_shared/plain-english.md) | Human-facing wording |

**Not this skill:** bugs or small clear enhancements → [`file-github-issue`](../file-github-issue/SKILL.md); open `question` review → [`clarify-github-issue`](../clarify-github-issue/SKILL.md); elucidating `help wanted` into `todo` → [`elucidate-design-agent`](../elucidate-design-agent/SKILL.md); implementing `todo` → [`resolve-issue-agent`](../resolve-issue-agent/SKILL.md); verifying `resolved` → [`review-issue-agent`](../review-issue-agent/SKILL.md).

## Route: this vs file-github-issue

| Signal | Skill |
|--------|-------|
| Small, clear, one behavior | [`file-github-issue`](../file-github-issue/SKILL.md) |
| Multi-module, CLI + daemon, config schema, budgets, or fuzzy scope | **This skill** |
| Unsure on a **feature** | Prefer **this skill** |

Agent decides. Do not double-file the same ask.

## Dimensions (preferred order)

Each point should mostly engender the next. Prefer this order; **judgement**
on depth and sequencing (skip ahead or loop back when the owner jumps).

1. **Functional** — required behavior and explicit non-goals
2. **Non-functional** — startup latency, disk/memory/log retention, multi-repo isolation, security (loopback/auth), backwards compatibility, Linux + macOS support
3. **CLI / UX** — commands, flags, human vs JSON output, exit codes, error clarity
4. **Architectural** — components, who talks to whom, sequences, where state lives; **capture owner intent**, **propose** sequences from `src/agent_orc/`, **flag** conflicts with existing design
5. **Algorithmic / schematic** — config keys, API payloads, file schemas, parsing/retention rules

Unaffected dimension → short **“not affected”** remark; do not invent detail.
Gaps or inconsistencies → flag and clarify with the owner before filing.

## Labels (after capture)

| Ambiguity | Labels |
|-----------|--------|
| Confirmed pack | `help wanted` + `enhancement` |
| High — design still open | `question` only |

Same label set on container and its subs unless a sub is clearly design-only
(`question`) while others are confirmed (`help wanted` + `enhancement`). Prefer
one mode for the whole set when practical.

Ensure labels exist (same `gh label create` pattern as `file-github-issue`).

## Workflow

```text
- [ ] 1. Intake + route
- [ ] 2. Duplicate search → confirm if matches
- [ ] 3. Interview (dimensions; flag gaps)
- [ ] 4. Draft pack (+ proposed architecture)
- [ ] 5. Owner confirm (required)
- [ ] 6. Docs gate (expect follow-up when CLI/config/architecture change)
- [ ] 7. Choose labels by ambiguity
- [ ] 8. File container + subs via file-github-issue patterns → link → stop
```

### 1. Intake + route

Take the feature ask. If light → hand off to `file-github-issue` and stop.
Else continue here. Ask only for missing functional seed if the ask is empty.

### 2. Duplicate search

Same as `file-github-issue`: search open issues; if plausible matches, **stop and
confirm** (skip / comment / file anyway). Do not file until they choose.

### 3. Interview

Walk dimensions with judgement. Prefer cascade; probe only what matters.
When proposing architecture, skim relevant files under `src/agent_orc/` enough
to name real modules — no deep refactor research.

### 4. Draft pack

Build the pack from [`references/requirement-pack.md`](references/requirement-pack.md).
Include open questions and conflict flags.

### 5. Owner confirm (required)

Show the pack in chat. Get explicit OK (and answers to remaining blockers)
**before** creating issues. Unlike `file-github-issue`, do **not** submit without
this confirm.

### 6. Docs gate

When CLI flags, config keys, or module architecture change, docs follow-up is
expected (`docs/usage.md`, `docs/config.md`, `docs/architecture.md`). Still
**confirm** with the owner before noting `## Docs follow-up`. If they decline,
omit it and still file. Do not edit docs here.

### 7–8. File

Follow [`references/filing.md`](references/filing.md):

- **≥2 workstreams** → container + sub-issues; link with `addSubIssue`
- **1 shippable slice** → one issue via `file-github-issue` (no empty container)
- Reuse `file-github-issue` templates, plain English, and submit commands
- Reply with all URLs; stop

## Rules

- Owner confirm before any `gh issue create` from this skill.
- Propose architecture; never invent “decided” schema/contracts the owner did not accept.
- Plain English above any `## For agents` block.
- Prefer `gh`; label every filed issue.
- No implementation, no PR, no docs edits in this skill.
