# slack source

## Handles
Conversations: what people said about the topic in channels, threads and DMs the user can see.

## Requires
- A Slack MCP search tool: `slack_search_public_and_private`, else `slack_search_public` (public channels only, say so in the brief).

## Search
- Search the topic's name and its obvious variants (client name, project codename, key people), newest first.
- For each hit worth keeping, read its thread (`slack_read_thread`): the answer is usually a reply, not the hit.
- Default window: the last 90 days, unless the topic asks for more.

## Record
- `--title`: channel and the gist, e.g. `#eng-acme: rollout paused for data fix`.
- `--url`: the message permalink.
- `--excerpt`: the message's own words, cut to what matters.
- `--at`: the message's date.

## Gaps
No Slack tool connected → `no Slack MCP connected`. Searched and nothing relevant → `no messages in <window>`.
