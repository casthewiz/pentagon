# Source contract

Every source is a markdown file with these sections, registered under
`sources` in config. A source is a procedure, not an essay: keep it short.

```markdown
# <name> source

## Handles
What this source knows about, in one or two lines.

## Requires
How to tell it's reachable here. Each line is something the agent can check
(a tool is available, a command succeeds). If none is met, record a gap.

## Search
How to find what it says about a topic: which tools, which queries, how far
back, when to read a whole thread or page instead of the hit.

## Record
What one finding is here: its `--title`, `--url` (a permalink, never a
search URL), `--excerpt` (the source's own words, cut short), and `--at`.

## Gaps
When to record a gap instead of findings, and the reason to give.
```

## Registering a source

`defaults.json` registers pentagon's; add your own in `~/.pentagon/config.json`
(or a project's `.pentagon/config.json`), with `doc` relative to the repo or
absolute:

```json
{"sources": {"jira": {"doc": "/Users/me/pentagon-sources/jira.md", "via": "mcp"}}}
```

`via: "mcp"` means the source runs through the agent's own tools, which a
script can't see, so `pentagon.py doctor` reports it as agent-confirm. A
source that runs a script instead declares `requires` (`env`, `cmd`, `file`),
which doctor checks. `null` removes a source.
