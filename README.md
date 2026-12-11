# Pentagon

**A portable harness for gathering intelligence.** Ask about a client, a
project, a person or a decision; your agent canvasses every source it can
reach (Slack, Notion, Linear, Granola, Zoom, and any you add), records what
each one said with a link back to it, notes where a source had nothing, and
writes a cited brief. Works in Claude Code, Codex and Grok Build.

```bash
git clone https://github.com/casthewiz/pentagon.git ~/Documents/GitHub/pentagon
python3 ~/Documents/GitHub/pentagon/pentagon.py install
```

Then ask your agent to "canvass Acme Corp" or "brief me on the Q3 launch".

## How it works

1. **Open a dossier** for the topic.
2. **Canvass each source** by following its [source doc](sources/CONTRACT.md):
   check it's reachable, search it, and record each finding (title, permalink,
   the source's own words, date), or a gap saying why there's nothing.
3. **Write the brief**: what the topic is now, what was decided and by whom,
   what's open, who to ask. Every fact cites a finding.

Sources run through the agent's own MCP connectors, so there are no API keys
to manage: if your agent can reach a tool, pentagon can use it. The skill is
[pentagon-canvass](skills/pentagon-canvass/SKILL.md).

## Hooks

`install` also adds a hook to each host (Claude Code's and Codex's
`PreToolUse`, Grok Build's `beforeMCPExecution` and `beforeShellExecution`)
that logs every MCP call and which dossiers a session writes to, so each
dossier lists the calls behind it, including searches that found nothing. It
never blocks a tool. Codex runs it once you trust it with `/hooks`.

## The CLI

`pentagon.py` (Python 3.8+, standard library only) keeps dossiers in
`~/.pentagon/pentagon.db` (`$PENTAGON_HOME` moves it):

| Command | Does |
| --- | --- |
| `dossier new TOPIC` | Opens a dossier, prints its id |
| `dossier list` / `dossier show ID [--json]` | Lists dossiers / prints one as markdown or JSON |
| `dossier brief ID FILE` | Attaches the brief |
| `finding add ID --source S --excerpt TEXT [--title] [--url] [--at]` | Records a finding |
| `gap add ID --source S --reason TEXT` | Records a source that had nothing |
| `install` | Links the skills and hooks into every agent host it finds |
| `doctor` / `config` | Shows hosts and sources / prints the merged config |

## Configuration

Hosts and sources are declared in [defaults.json](defaults.json), layered
with `~/.pentagon/config.json` and a project's `.pentagon/config.json`. Later
layers win: dicts merge, other values replace, `null` deletes. Adding a
source is a markdown doc and one config line; see the
[source contract](sources/CONTRACT.md).

## The app

A desktop app (Tauri) shows every dossier: the brief, coverage by source with
gaps called out, and the findings with links back to each source. It reads the
same database and fills in live while a canvass runs.
Each dossier's pentagon shows its state, checked in this order:

| State | When | Pentagon |
| --- | --- | --- |
| Canvassing | written to in the last 2 minutes | spins fast on Y |
| Failed | no brief, and nothing written for 15 minutes: the canvass stopped | stands still under a `!` |
| Waiting | no brief yet | tumbles slowly on X |
| Gaps | briefed, some source had nothing | wobbles on X |
| Done | briefed, no gaps | flips now and then on Y |

A write is a finding, a gap, or an MCP call the [hooks](#hooks) tied to the dossier.

```bash
cd app && cargo run --release
```

## Tests

```bash
python3 test_pentagon.py && (cd app && cargo test)
```

## License

MIT — see [LICENSE](LICENSE).
