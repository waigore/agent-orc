# Feature issue template

**Title:** `[Feature] <short capability>`

**Labels:** `help wanted`, `enhancement`

```markdown
## Summary
<what the user wants>

## Reason
<why it matters — operator need, reliability gap, or usability pain>

## Impact analysis
- Docs/specs touched: <docs/usage.md | docs/config.md | docs/architecture.md | none>
- Scope guess: <small | medium | large>
- Platforms: <Linux + macOS | Linux only | macOS only | scoped>
- Backwards compatibility: <compatible | breaking — notes>
- Dependencies / risks: <…>
- Alternatives considered: <… or “none”>

## Proposal
<concrete behavior the issue is asking for>

## Acceptance
- [ ] Behavior works as described on the scoped platforms
- [ ] Tests cover the change (unit / integration)
- [ ] Docs updated if CLI flags, config keys, or architecture change (only after user confirmed follow-up)
```

Optional (only after user confirms docs follow-up):

```markdown
## Docs follow-up
- Pages: <docs/usage.md | docs/config.md | docs/architecture.md>
- Change needed: <new or revised behavior summary>
```

Optional (machine-oriented detail at the end):

```markdown
## For agents
- Related modules / files: <src/agent_orc/...>
- Config keys / CLI flags: <…>
- Related open issues checked: <none or #N…>
```
