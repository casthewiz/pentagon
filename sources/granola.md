# granola source

## Handles
Meetings: what was said, decided and assigned in recorded meetings.

## Requires
- Granola MCP tools: `search_meetings`, `get_meetings`, `search_transcripts`.

## Search
- `search_meetings` with the topic (and the participant or company when there is one).
- Read each relevant meeting's notes (`get_meetings`), then `search_transcripts` for the exact numbers, decisions or quotes the notes leave out.

## Record
- `--title`: meeting title and date.
- `--url`: the Granola note URL.
- `--excerpt`: the decision or statement, paraphrased unless it's verbatim from the transcript.
- `--at`: the meeting date.

## Gaps
No Granola tool connected → `no Granola MCP connected`. Nothing found → `no meetings match`.
