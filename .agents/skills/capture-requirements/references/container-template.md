# Container issue template

**Title:** `[Feature] <theme> (container)`

**Labels:** `help wanted`+`enhancement` **or** `question` (same mode as the set)

```markdown
## Summary
<1–2 sentences: the feature theme and operator/agent-facing outcome>

## Why
<reason / operational need>

## Requirement summary
- Functional: <one short paragraph>
- Non-functional: <budgets or “not affected”>
- CLI / UX: <commands/outputs, or “not affected”>
- Architectural: <intent + proposed locus>
- Algorithmic / schematic: <config/schema/rules, or “not affected”>

## Sub-issues
Tracked as GitHub sub-issues (created with this container):
- <title — workstream>
- <…>

## Acceptance (theme)
- [ ] User-visible outcome works on the scoped platforms
- [ ] Sub-issues cover the agreed workstreams
- [ ] Docs updated if CLI flags, config keys, or architecture change (only after confirmed follow-up)

## Impact analysis
- Docs/specs touched: <docs/usage.md | docs/config.md | docs/architecture.md | none>
- Scope guess: <medium | large>
- Platforms: <Linux + macOS | scoped>
- Backwards compatibility: <compatible | breaking — notes>
- Dependencies / risks: <…>

## For agents
- Skill: capture-requirements
- Ambiguity mode: <help wanted+enhancement | question>
- Related open issues checked: <none or #N…>
```

Optional (only after owner confirms docs follow-up):

```markdown
## Docs follow-up
- Pages: <docs/usage.md | docs/config.md | docs/architecture.md>
- Change needed: <new or revised behavior summary>
```
