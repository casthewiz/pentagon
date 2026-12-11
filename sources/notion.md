# notion source

## Handles
Written docs: specs, decisions, wikis, meeting notes and project pages.

## Requires
- A Notion MCP search tool (`notion-search`) and fetch tool (`notion-fetch`).

## Search
- Search the topic, then fetch the top pages: titles mislead, read the page.
- Prefer decisions, owners and open questions over background.
- Follow a link out of a page only when it's the spec or decision the page points to.

## Record
- `--title`: the page title.
- `--url`: the page's notion.so URL.
- `--excerpt`: the passage that matters, in the page's words.
- `--at`: the page's last edit date.

## Gaps
No Notion tool connected → `no Notion MCP connected`. Nothing found → `no pages match`.
