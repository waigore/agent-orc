# Skills catalog

Canonical skill bodies live here (one folder per skill). Maintain this catalog — not a full inventory in `AGENTS.md`.

Native facades (Cursor / OpenCode / Grok / Hermes) and authoring rules: [`docs/skills.md`](../../docs/skills.md).

## Catalog

| Skill | Purpose |
|-------|---------|
| [`file-github-issue`](file-github-issue/SKILL.md) | File a bug report or focused enhancement issue on GitHub using the repo's templates and labels |
| [`capture-requirements`](capture-requirements/SKILL.md) | Capture large, multi-system, or ambiguous features, confirm a requirement pack, and file a container issue with linked sub-issues |
| [`clarify-github-issue`](clarify-github-issue/SKILL.md) | Review one open `question` issue in chat to accept (rewrite to work-item template, `help wanted` + type) or reject |
| [`elucidate-design-agent`](elucidate-design-agent/SKILL.md) | Turn an open `help wanted` issue (or docs gap) into a concrete `todo` work item |
| [`resolve-issue-agent`](resolve-issue-agent/SKILL.md) | Implement one open `todo` issue (code, tests, docs), open a PR citing `Refs #N`, and flip to `resolved` after merge |
| [`review-issue-agent`](review-issue-agent/SKILL.md) | Verify one open `resolved` issue against merged code, tests, and docs, then close or return to `todo` |
| [`babysit-pr-agent`](babysit-pr-agent/SKILL.md) | Unblock one same-repo PR with merge conflicts or failing checks so auto-merge can squash it |
