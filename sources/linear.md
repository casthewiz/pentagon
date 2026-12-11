# linear source

## Handles
Tracked work: issues, projects, their status, owners and discussion.

## Requires
- A Linear MCP issue search tool (`list_issues` with a `query`).

## Search
- `list_issues` with the topic as `query`; for a project, `list_projects` then its issues.
- Read comments (`list_comments`) on issues that are blocked, disputed or recently active.
- Note status and assignee: they're often the finding.

## Record
- `--title`: issue key and title, e.g. `ENG-123 Pause Acme rollout`.
- `--url`: the issue URL.
- `--excerpt`: status, assignee, and the line from the description or comment that matters.
- `--at`: last updated.

## Gaps
No Linear tool connected → `no Linear MCP connected`. Nothing found → `no issues match`.
