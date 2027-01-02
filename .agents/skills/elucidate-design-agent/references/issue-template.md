# Work-item template (elucidate design)

**Default (new docs-gap issue):** feature template + labels `todo`, `enhancement`.

**Intake rewrite (`help wanted` or cited `question`):** feature or bug template;
labels `todo` + `enhancement` or `bug`; remove `help wanted` and/or `question`.

| Type | Template | Title |
|------|----------|-------|
| `enhancement` (default) | [`../../file-github-issue/references/feature-template.md`](../../file-github-issue/references/feature-template.md) | `[Feature] <short capability>` |
| `bug` | [`../../file-github-issue/references/bug-template.md`](../../file-github-issue/references/bug-template.md) | `[Bug] <short symptom>` |

Land the precise design in `## Proposal` (feature) or `## Expected` / `## Analysis` (bug). Put module paths, config keys, and CLI flag names in `## For agents` at the end.

## Mandatory Acceptance checkboxes

Always include:

```markdown
## Acceptance
- [ ] Behavior works as described on Linux and macOS (or explicitly scoped otherwise); check: <one sentence>
- [ ] Unit / integration tests cover the change (or “none — docs only”)
- [ ] Update docs listed in Docs follow-up so they match the implemented behavior (or “none — docs already match”)
```

## Docs follow-up

Include when CLI flags, config keys, or architecture change:

```markdown
## Docs follow-up
- Pages: <docs/usage.md | docs/config.md | docs/architecture.md>
- Change needed: <accepted behavior summary>
```

## Field hints (ambiguity → work item)

| Material | Into feature | Into bug |
|----------|--------------|----------|
| What was unclear | `## Summary` / `## Reason` | `## Summary` / `## Actual` |
| Precise reading | `## Proposal` | `## Expected` (+ `## Analysis` notes) |
| Rationale / scope / risks | `## Reason` / `## Impact analysis` | `## Analysis` |
| Follow-through | `## Acceptance` + optional `## Docs follow-up` | same |
| Paths / keys / flags | `## For agents` | `## For agents` |
