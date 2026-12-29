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

## Structures

Someone else's PRD, RFC or DACI has its own sections. Give your agent their
template ("capture this as our RFC format") and it's kept as a
[structure](structures/CONTRACT.md) in `~/.pentagon/structures/`, on your
machine only. Then ask for a dossier in that shape ("write dossier 3 as an
RFC"): the [pentagon-structure](skills/pentagon-structure/SKILL.md) skill
writes it beside the brief, checks it, and publishes it where you say.

`output check` fails a document that misses a section, leaves one uncited
without saying so, fills one that's someone else's, keeps the template's
prompts, or links to anything that isn't a finding. Once published, a page is
never filed as evidence for the dossier it came from.

## Prism

A canvass is a snapshot. Prism keeps a dossier current once you follow it:

```bash
python3 pentagon.py prism follow 3 --alias "Acme" --alias "Acme Corp"
python3 pentagon.py prism install     # sweep on a schedule (launchd)
```

New mentions reach a followed dossier two ways:

- **Sweeps.** Each source with a [sweep module](sources/CONTRACT.md#sweeping)
  is searched for the aliases since its cursor, every `--every` minutes
  (default 60). Linear, Slack and Notion have one; each needs a token
  (`LINEAR_API_KEY`, a Slack user token with `search:read` as
  `SLACK_USER_TOKEN`, a Notion integration token as `NOTION_TOKEN`). Put
  them in the keychain so scheduled runs can read them:
  `security add-generic-password -s pentagon -a LINEAR_API_KEY -w`.
- **In passing.** When any agent's MCP call returns text naming an alias, the
  hooks file it as a finding, cited with the nearest link. That costs nothing:
  the agent fetched it anyway.

A hit that names an alias (plural and possessive count) is a finding. Any
other search hit goes to the dossier's **Unsorted** bin, which a
[classifier](classifiers/CONTRACT.md) sorts if you pick one
(`"prism": {"classifier": "claude"}`), or you do in the app. Budgets in
config keep sweeps cheap:

```json
{"prism": {"every_minutes": 60, "tick_minutes": 5, "lookback_days": 7,
           "budget": {"items_per_sweep": 500, "classify_items_per_day": 200, "unsorted_ttl_days": 14}}}
```

A sweep stops at `items_per_sweep` and picks up there next time;
`prism sweep --estimate` and `prism classify --estimate` count what they would
do without writing anything.

## Hooks

`install` also adds a hook to each host. Before a call (Claude Code's and
Codex's `PreToolUse`, Grok Build's `beforeMCPExecution` and
`beforeShellExecution`) it logs every MCP call and which dossiers a session
writes to, so each dossier lists the calls behind it, including searches that
found nothing. After one (`PostToolUse`, `afterMCPExecution`) it files what
the call returned about followed dossiers, except the ones that session is
canvassing itself. It never blocks a tool. Codex runs it once you trust it
with `/hooks`.

## The CLI

`pentagon.py` (Python 3.8+, standard library only) keeps dossiers in
`~/.pentagon/pentagon.db` (`$PENTAGON_HOME` moves it):

| Command | Does |
| --- | --- |
| `dossier new TOPIC` | Opens a dossier, prints its id |
| `dossier list` / `dossier show ID [--json]` | Lists dossiers / prints one as markdown or JSON |
| `dossier brief ID FILE [--format F]` | Attaches the brief: the output named `brief` |
| `output add ID FILE [--name N] [--format F] [--structure S]` | Attaches any other output; named after the file unless `--name` says otherwise; the same name again replaces it |
| `output check ID NAME` | Says how an output departs from its structure; exits 1 if it does |
| `output published ID NAME URL` / `unpublished ID NAME` | Records the page an output was published to / forgets it |
| `structure list [--json]` | Lists the structures and what's wrong with any; exits 1 if something is / everything about them, and the outputs that follow each |
| `finding add ID --source S --excerpt TEXT [--title] [--url] [--at]` | Records a finding |
| `gap add ID --source S --reason TEXT` | Records a source that had nothing |
| `prism follow ID [--alias A ...] [--every MIN]` / `unfollow ID` / `list` | Follows a dossier / stops / lists what's followed |
| `prism sweep` / `classify` / `run [--estimate]` | Sweeps due dossiers / sorts unsorted hits / both |
| `prism install` / `uninstall` | Schedules `prism run` with launchd / stops it |
| `app install` / `build` / `uninstall` | Builds the app into `/Applications` and rebuilds it on pull / rebuilds now / stops rebuilding |
| `install` | Links the skills and hooks into every agent host it finds |
| `doctor` / `config` | Shows hosts, sources, classifiers and prism / prints the merged config |

A dossier holds any number of outputs, each stored with its format:
`markdown` (`.md`, `.markdown`, or no extension), `html` (`.html`, `.htm`) or
`text` (`.txt`). It comes from `--format` or the extension, never from the
contents; any other extension needs `--format`.

## Configuration

Hosts, sources, classifiers and prism's budgets are declared in [defaults.json](defaults.json), layered
with `~/.pentagon/config.json` and a project's `.pentagon/config.json`. Later
layers win: dicts merge, other values replace, `null` deletes. Adding a
source is a markdown doc and one config line; see the
[source contract](sources/CONTRACT.md).

## The app

A desktop app (Tauri) shows every dossier: its outputs, coverage by source with
gaps called out, and the findings with links back to each source. It reads the
same database and fills in live while a canvass runs or prism files something.

Each output opens in the viewer for its stored format, and you can switch:

| Format | Views |
| --- | --- |
| `markdown` | Markdown, HTML source, Raw |
| `html` | HTML, Raw |
| `text`, or one this build doesn't know | Raw |

Rendered outputs keep their own CSS but can't run scripts or load anything
remote. Their links open in your browser.

**Structures**, at the top of the sidebar, lists every
[structure](#structures) you've captured: where it came from, who fills each
section, what's wrong with its file, and which dossiers have an output in it.
Each dossier lists its own the same way: whether each output passes
`output check`, and the page it was published to. The app gets this from
`~/.pentagon/repo/pentagon.py`, so it needs `python3`; it never edits a
structure.

Each dossier's pentagon shows its state, checked in this order:

| State | When | Pentagon |
| --- | --- | --- |
| Canvassing | written to in the last 2 minutes | spins fast on Y |
| Listening | prism follows it | holds still, radar rings going out |
| Failed | no brief, and nothing written for 15 minutes: the canvass stopped | stands still under a `!` |
| Waiting | no brief yet | tumbles slowly on X |
| Gaps | briefed, some source had nothing | wobbles on X |
| Done | briefed, no gaps | flips now and then on Y |

A write is a finding, a gap, or an MCP call the [hooks](#hooks) tied to the dossier.
Findings prism filed say how they got there: a sweep, in passing, or classified.

To put it in `/Applications` and keep it current:

```bash
python3 pentagon.py app install
```

That builds `Pentagon.app` from this checkout (it needs Rust and
`cargo install tauri-cli --locked`) and adds git hooks: whenever the default
branch picks up changes to `app/` (a pull, merge, rebase or checkout), the app
rebuilds in the background, quits and reopens if it was open. The log is
`~/.pentagon/app-build.log`; `app build` rebuilds by hand and `app uninstall`
removes the hooks. A hook of your own already in place is left alone. To run
it without installing, `cd app && cargo run --release`.

## Tests

```bash
python3 test_pentagon.py && (cd app && cargo test)
```

## License

MIT — see [LICENSE](LICENSE).
