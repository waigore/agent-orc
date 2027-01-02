---
name: file-github-issue
description: |-
  File a GitHub issue on agent-orc from a bug report or feature request:
  classify type, interview only for missing details, search open duplicates
  and confirm if any match, analyze docs alignment (docs/usage.md,
  docs/config.md, docs/architecture.md), ensure labels help wanted +
  bug|enhancement, and submit via gh without a final draft confirm. Confirm
  with the user before noting a docs follow-up when docs conflict or are
  silent. Hand off large, multi-system, or ambiguous features to
  capture-requirements instead.

  Examples:
    - "ctrl-c leaves a worktree behind on macOS" → bug interview → analysis → issue
    - "add a --timeout flag to agent-orc" → feature reason + impact → issue
    - "file this as an issue" → classify, then same path
---

# File GitHub issue

One user report → one GitHub issue (or stop after duplicate confirm). Deliverable: issue URL. Do not fix, open a PR, assign, or edit docs in this skill.

Repo: `waigore/agent-orc` (or current `gh` remote). Use `gh`.

## Sources

| Source | Role |
|--------|------|
| [`docs/usage.md`](../../../docs/usage.md) | CLI flags, lifecycle, logs, and daemon behavior |
| [`docs/config.md`](../../../docs/config.md) | Config merge, env expansion, and orchestrator/agent keys |
| [`docs/architecture.md`](../../../docs/architecture.md) | Module boundaries and runtime design |
| [`AGENTS.md`](../../../AGENTS.md) | Repo rules and layout |
| [`references/bug-template.md`](references/bug-template.md) | Bug issue body |
| [`references/feature-template.md`](references/feature-template.md) | Feature issue body |
| [`../_shared/plain-english.md`](../_shared/plain-english.md) | Human-facing wording |

**Not this skill:** large, multi-system, or ambiguous **feature** capture → [`capture-requirements`](../capture-requirements/SKILL.md) (hands back here to file); open `question` review → [`clarify-github-issue`](../clarify-github-issue/SKILL.md); elucidating `help wanted` into `todo` → [`elucidate-design-agent`](../elucidate-design-agent/SKILL.md); implementing `todo` → [`resolve-issue-agent`](../resolve-issue-agent/SKILL.md); verifying `resolved` → [`review-issue-agent`](../review-issue-agent/SKILL.md).

## Labels

| Type | Labels |
|------|--------|
| Bug / defect | `help wanted`, `bug` |
| Feature / enhancement | `help wanted`, `enhancement` |

Ensure each label exists before filing (`gh label list`). Create missing ones:

```bash
gh label create "help wanted" --color 008672 --description "Extra attention is needed" || true
gh label create bug --color d73a4a --description "Something isn't working" || true
gh label create enhancement --color a2eeef --description "New feature or request" || true
```

Do not invent other labels. Leave assignee and milestone unset.

## Workflow

```text
- [ ] 1. Classify (bug vs feature)
- [ ] 2. Interview (fill gaps only)
- [ ] 3. Duplicate search → confirm if matches
- [ ] 4. Analyze (+ docs alignment)
- [ ] 5. Docs gate (confirm only if update needed)
- [ ] 6. Ensure labels → submit issue → stop
```

### 1. Classify

- **Bug / defect:** broken or unexpected behavior versus documented behavior.
- **Feature:** new or expanded capability. If the feature is large, multi-system, or ambiguous, **hand off** to [`capture-requirements`](../capture-requirements/SKILL.md) and stop.

If unclear, ask once: bug or feature? Then continue.

### 2. Interview

Ask **only** for missing fields. Do not re-ask what the user already gave.

**Bug (required before submit):**

1. Description / summary
2. Expected result (cite `docs/` if known)
3. Actual result
4. Steps to reproduce (numbered)

**Environment (bugs — optional):** Record OS (`Linux` / `macOS`), Python/uv version, provider CLI + version, and commit **only** when the user stated them or the report is clearly environment-specific. Do **not** ask otherwise. Omit `## Environment` from the body when not provided or not relevant.

**Feature (all required before submit):**

1. Summary of the capability
2. Reason (why it matters)
3. Enough detail for impact analysis (scope, platforms or providers touched if stated)

### 3. Duplicate search

Search **open** issues before filing:

```bash
gh issue list --state open --limit 50 --search "<key symptoms or capability words>"
```

Also skim recent open issues by label (`bug` or `enhancement`) if search is thin.

If a plausible duplicate exists: **stop and confirm with the user** — link candidate(s), ask whether to skip, comment on the existing issue, or file a new one anyway. Do not file until they choose.

If none: continue (no "no duplicates" confirmation needed).

### 4. Analyze

**Bug:** likely locus, docs alignment (`matches docs` / `conflicts with docs` / `docs silent`), severity, repro confidence. Fill Analysis on the bug template.

**Feature:** docs/specs touched, scope guess, platforms (Linux + macOS / scoped), backwards compatibility, dependencies/risks, alternatives considered. Fill Impact analysis on the feature template.

Skim code under `src/agent_orc/` only enough to ground "likely locus" / impact — no deep refactor research.

### 5. Docs gate

If the report **conflicts** with `docs/usage.md`, `docs/config.md`, or `docs/architecture.md`, or needs behavior those docs do not cover:

- Ask whether to note a docs follow-up on the issue.
- Only if the user says yes: add `## Docs follow-up` (paths + why).
- If no: omit that section; still file the issue.
- If docs already match: no docs section, no ask.

Do **not** edit docs here.

### 6. Submit

Build title + body from the matching template. Submit **without** a final draft confirm once interview + analysis (+ docs gate if any) are done.

```bash
gh issue create --title "<title>" --label "help wanted" --label <bug|enhancement> --body "$(cat <<'EOF'
<body>
EOF
)"
```

Reply with the issue URL. Stop.

## Rules

- Environment only when stated or clearly relevant; otherwise omit.
- No final "approve this draft?" step after analysis (duplicate and docs-gate confirms only).
- One issue per report; do not batch unrelated items.
- Prefer `gh`; do not leave issues unlabelled.
- Plain English in titles, bodies, and comments ([`../_shared/plain-english.md`](../_shared/plain-english.md)).
