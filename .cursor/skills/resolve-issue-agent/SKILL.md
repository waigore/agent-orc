---
name: resolve-issue-agent
description: |-
  Autonomously take one open GitHub issue labelled todo, implement every task
  on it (code, unit/integration tests, and docs follow-ups), verify with ruff
  and pytest coverage, open a PR citing Refs #N, arm squash auto-merge, and
  stop (babysit-pr-agent handles CI retries); on a subsequent pass after fix
  PR(s) merge, comment with proof + PR links, add resolved, and remove todo.
  One issue per run. Ask the user only on true blockers. Use when the user or
  automation asks to resolve a todo issue or run the resolve-issue agent.

  Examples:
    - no target → pick an open todo by judgement; resolve or advance it; stop
    - "#25" or "resolve #25" → that issue only
    - continuous dispatch → same as no target; exit cleanly if queue empty
---

# Resolve issue agent (facade)

Canonical instructions: [`.agents/skills/resolve-issue-agent/SKILL.md`](../../../.agents/skills/resolve-issue-agent/SKILL.md).

Read that file and its `references/` as needed, then run the workflow there. Do not invent a parallel process.
