# Requirement pack (chat confirm)

Show the owner this shape before filing. Omit or mark **not affected** for
unused dimensions. Keep the main text plain English.

```markdown
## Theme
<one feature theme>

## Functional
- Behavior: <what must happen>
- Out of scope: <explicit non-goals, or none>
- Acceptance (user-visible): <bullets>

## Non-functional
- Startup / response latency: <target or not affected>
- Disk / memory / log retention: <budget or not affected>
- Multi-repo isolation / security: <notes or not affected>
- Backwards compatibility: <notes or not affected>
- Platforms (Linux + macOS): <both | scoped | not affected>

## CLI / UX
- Commands / flags / flows: <entrypoints, subcommands, output formats>
- Exit codes / error handling: <notes or not affected>
- Human vs JSON output: <notes or not affected>

## Architectural
- Owner intent: <where they think it lives>
- Proposed components: <modules under src/agent_orc/ — from codebase skim>
- Sequences: <who calls whom; happy path>
- State / storage: <stored/retrieved where>
- Conflicts / risks: <vs current architecture, or none>

## Algorithmic / schematic
- Config keys / defaults: <or not affected>
- API payloads / file schemas: <or not affected>
- Parsing / retention / retry rules: <or not affected>

## Open questions
- <gaps to resolve before or via question issues>

## Docs
- Status: <matches | silent | conflicts> — <docs/usage.md, docs/config.md, docs/architecture.md>
- Follow-up proposed: <yes/no — awaiting owner confirm>

## Filing plan
- Ambiguity mode: <help wanted+enhancement | question>
- Container + subs: <titles>, or <single issue>
```

Optional short `## For agents` only after owner confirm, when filing:

```markdown
## For agents
- Pack dimensions covered: <list>
- Related modules: <src/agent_orc/...>
- Related open issues checked: <none or #N…>
```
