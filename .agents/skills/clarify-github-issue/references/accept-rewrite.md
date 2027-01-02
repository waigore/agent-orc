# Accept rewrite (question → work item)

On **every** accept (as-written or revised), replace the issue body with the
work-item template for the chosen type. Do **not** leave Ambiguity / Proposed
design / Required work in place.

| Type | Template | Title |
|------|----------|-------|
| `enhancement` | [`../../file-github-issue/references/feature-template.md`](../../file-github-issue/references/feature-template.md) | `[Feature] <short capability>` |
| `bug` | [`../../file-github-issue/references/bug-template.md`](../../file-github-issue/references/bug-template.md) | `[Bug] <short symptom>` |

## Field mapping (question → feature)

| From question | Into feature |
|---------------|--------------|
| Summary (+ short Ambiguity if needed) | `## Summary` |
| Why this reading / operator need | `## Reason` |
| Docs touched, scope, Linux + macOS, compatibility, risks, alternatives | `## Impact analysis` |
| Proposed design (accepted text) | `## Proposal` |
| Required work + user-visible check | `## Acceptance` (see mandatory checkboxes below) |
| Docs pages to edit | `## Docs follow-up` (include when docs change) |
| For agents | `## For agents` (optional short block at the end) |

Bug path: map Proposed design → `## Expected` / `## Analysis` notes; keep `## Acceptance` and optional `## Docs follow-up` the same way.

## Mandatory Acceptance checkboxes

Always include these on accept:

```markdown
## Acceptance
- [ ] Behavior works as described on Linux and macOS (or explicitly scoped otherwise); check: <one sentence>
- [ ] Unit / integration tests cover the change (or “none — docs only”)
- [ ] Update docs listed in Docs follow-up so they match the accepted behavior (or “none — docs already match”)
```

## Docs follow-up

Include when CLI flags, config keys, or module architecture change:

```markdown
## Docs follow-up
- Pages: <docs/usage.md | docs/config.md | docs/architecture.md>
- Change needed: <accepted behavior summary>
```
