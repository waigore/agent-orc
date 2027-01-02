# Review comments (≤150 words)

Every review comment (fail **or** close note) must be **≤150 plain-English words**. No stacks of checklists, no pasted logs, no code fences unless a single short command or path is essential.

Count words before posting. If over: cut; link the PR instead.

## Fail → back to `todo`

```markdown
Not verified yet. <gap vs Acceptance in ≤2 sentences>.
See <PR URL>. Returning to todo for revision.
```

## Pass (container with open sub-issues) → back to `todo`

```markdown
Verified this slice, but open sub-issues remain (#…). Keeping open and returning to todo until they close.
PRs: <URLs>.
```

## Pass (leaf) → close

```markdown
Verified against the issue acceptance, docs, and tests on main (<checks run>). Closing.
PRs: <URLs>.
```
