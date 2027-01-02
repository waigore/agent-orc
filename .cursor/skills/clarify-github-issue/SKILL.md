---
name: clarify-github-issue
description: |-
  Chat with the agent-orc owner to accept, revise, or reject one open GitHub
  issue labelled question. On accept (as-written or with revisions): rewrite
  the issue body to the feature or bug work-item template, comment what
  changed, remove question, and add help wanted plus bug or enhancement. On
  reject: close the issue as not planned. One issue per run. Use when the user
  asks to clarify a question issue, review a design proposal, or run the
  clarify-github-issue skill.

  Examples:
    - no target → pick one open question; interview in chat; accept/reject
    - "#42" or "clarify #42" → that question issue only
    - "accept with these changes…" → rewrite to feature/bug template; help wanted + type
---

# Clarify GitHub issue (facade)

Canonical instructions: [`.agents/skills/clarify-github-issue/SKILL.md`](../../../.agents/skills/clarify-github-issue/SKILL.md).

Read that file and its `references/` as needed, then run the workflow there. Do not invent a parallel process.
