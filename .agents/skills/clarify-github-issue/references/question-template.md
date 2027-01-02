# Question issue template

**Title:** plain English, e.g. `Clarify <theme>: <short ambiguity>`

**Labels:** `question` only

Incoming shape for open `question` issues. On accept, rewrite via [`accept-rewrite.md`](accept-rewrite.md).

```markdown
## Summary
<1–2 sentences: what is unclear and why it matters to operators or users>

## Ambiguity
<what is unclear, contradictory, or missing — cite docs/ pages and sections in plain words>

## Proposed design
<concrete behavior an owner can accept or reject>

## Why this reading
<rationale; prefer simplicity, safety, and backwards compatibility. Keep short.>

## Required work (after accept)
- [ ] Code / tests: <modules or checks to change, or “none — docs only”>
- [ ] Docs to update: <docs/usage.md | docs/config.md | docs/architecture.md | none>
- [ ] User-visible check: <one sentence acceptance>

## For agents
- Related modules / files: <src/agent_orc/...>
- Config keys / CLI flags: <…>
- Related open issues checked: <none or #N…>
```
