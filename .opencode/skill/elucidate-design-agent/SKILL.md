---
name: elucidate-design-agent
description: |-
  Analyze open help wanted issues (or agent-orc docs when that queue is empty)
  for unclear, contradictory, or underspecified behavior; write a concrete,
  unambiguous design; and land it as a GitHub work item labelled todo +
  enhancement (or bug when rewriting a cited defect) with no question label,
  no docs edits, no code, and no PR. In interactive mode, ask user intent
  once before posting. Use when the user asks to elucidate an issue, clarify
  doc gaps, prepare help wanted issues for work, or run the elucidate-design
  agent.

  Examples:
    - no target + open help wanted → elucidate one intake issue; flip to todo; stop
    - no target + empty help wanted → inspect docs/ for gaps; create todo+enhancement issue; stop
    - cited #N → rewrite that issue body to the work-item template; stop
    - interactive → ask intent (discuss-only / land / revise) before GitHub write
---

# Elucidate design agent (facade)

Canonical instructions: [`.agents/skills/elucidate-design-agent/SKILL.md`](../../../.agents/skills/elucidate-design-agent/SKILL.md).

Read that file and its `references/` as needed, then run the workflow there. Do not invent a parallel process.
