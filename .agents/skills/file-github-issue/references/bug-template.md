# Bug issue template

**Title:** `[Bug] <short symptom>`

**Labels:** `help wanted`, `bug`

```markdown
## Summary
<1–2 sentences>

## Environment
<!-- Include this section only when the user stated environment details or they are clearly relevant.
     Otherwise omit entirely. -->
- OS: <Linux | macOS>
- Python / uv: <version if known>
- Provider CLI / version: <grok | hermes | opencode | agy | cmd | N/A>
- Commit: <git SHA or “main @ <date>” if known>

## Steps to reproduce
1. …
2. …

## Expected
<what should happen; cite docs/ file and section if known>

## Actual
<what happened>

## Analysis
- Likely locus: <module/file or “unknown”>
- Docs alignment: <matches docs | conflicts with docs | docs silent>
- Severity: <blocker | major | minor | polish>
- Notes: <repro confidence, related code/PRs>

## Acceptance
- [ ] Expected behavior restored (or clarified via docs if docs were wrong)
- [ ] Regression test added where practical
```

Optional (only after user confirms docs follow-up):

```markdown
## Docs follow-up
- Pages: <docs/usage.md | docs/config.md | docs/architecture.md>
- Change needed: <conflict fix or new behavior summary>
```
