---
name: review-issue-agent
description: |-
  Autonomously take one open GitHub issue labelled resolved, verify merged
  implementation, tests, and docs updates against the issue acceptance, then
  either close with a brief note or return it to todo with a concise comment
  (<=150 plain-English words either way). Skip and wait if fix PRs are not
  merged. Containers stay open while any sub-issue is open — verified
  containers return to todo instead. One issue per run. Use when the user or
  automation asks to review a resolved issue or run the review-issue agent.

  Examples:
    - no target → pick an open resolved by judgement; review; stop
    - "#25" or "review #25" → that issue only
    - continuous dispatch → same as no target; exit cleanly if queue empty
---

# Review issue agent (facade)

Canonical instructions: [`.agents/skills/review-issue-agent/SKILL.md`](../../../.agents/skills/review-issue-agent/SKILL.md).

Read that file and its `references/` as needed, then run the workflow there. Do not invent a parallel process.
