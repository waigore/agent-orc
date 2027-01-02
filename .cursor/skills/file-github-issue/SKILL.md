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

# File GitHub issue (facade)

Canonical instructions: [`.agents/skills/file-github-issue/SKILL.md`](../../../.agents/skills/file-github-issue/SKILL.md).

Read that file and its `references/` as needed, then run the workflow there. Do not invent a parallel process.
