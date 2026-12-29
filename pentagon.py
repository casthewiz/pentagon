#!/usr/bin/env python3
"""pentagon: gather intelligence on a topic from every source an agent can reach, into cited dossiers.

  pentagon.py dossier new TOPIC | list | show ID [--json] | brief ID FILE
  pentagon.py output add ID FILE [--name NAME] [--format markdown|html|text] [--structure S]
  pentagon.py output check ID NAME | published ID NAME URL | unpublished ID NAME
  pentagon.py structure list [--json]
  pentagon.py finding add ID --source S --excerpt TEXT [--url U] [--title T] [--at WHEN]
  pentagon.py gap add ID --source S --reason TEXT
  pentagon.py prism follow ID [--alias A ...] [--every MIN] | unfollow ID | list
  pentagon.py prism sweep [--estimate] | classify [--estimate] | run | install | uninstall
  pentagon.py app build | install | uninstall
  pentagon.py install | doctor | config
  pentagon.py hook          (run by the agent host around each tool call, payload on stdin)
"""
import argparse
import fcntl
import importlib.util
import json
import os
import plistlib
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parent
HOME = Path(os.environ.get("PENTAGON_HOME", "~/.pentagon")).expanduser()

SCHEMA = """
create table if not exists dossiers (id integer primary key, topic text not null, created text not null, brief text);
create table if not exists findings (id integer primary key, dossier integer not null references dossiers(id),
  source text not null, title text, url text, excerpt text not null, at text, added text not null, via text);
create table if not exists gaps (id integer primary key, dossier integer not null references dossiers(id),
  source text not null, reason text not null, added text not null);
create table if not exists calls (id integer primary key, session text not null, tool text not null, input text, at text not null);
create table if not exists links (session text not null, dossier integer not null, primary key (session, dossier));
create table if not exists watches (dossier integer primary key references dossiers(id), aliases text not null,
  every integer not null, since text not null, last_swept text);
create table if not exists cursors (dossier integer not null, source text not null, at text not null, primary key (dossier, source));
create table if not exists candidates (id integer primary key, dossier integer not null references dossiers(id),
  source text not null, title text, url text, excerpt text not null, at text, added text not null, classified text, relevant integer);
create table if not exists outputs (dossier integer not null references dossiers(id), name text not null, format text not null,
  body text not null, added text not null, structure text, primary key (dossier, name));
create table if not exists published (dossier integer not null references dossiers(id), output text not null, url text not null,
  at text not null, primary key (dossier, output));
"""
# an output's format is declared or read off its extension, never guessed from its contents; the app has a viewer for each
FORMATS = ("markdown", "html", "text")
EXTENSIONS = {"": "markdown", ".md": "markdown", ".markdown": "markdown", ".html": "html", ".htm": "html", ".txt": "text"}
# where a structure's section labels can sit (structures/CONTRACT.md): a heading, a toggle's title, a table row's first cell, a bold lead-in
LABEL_AT = re.compile(r"""
    ^[ \t]*(?P<hashes>\#{1,6})[ ]+(?P<heading>.+)$
  | ^[ \t]*<toggle(?:[^>\n]*heading="h(?P<level>\d)")?[^>\n]*>\s*(?P<toggle>.+)$
  | ^[ \t]*\|(?P<cell>[^|\n]*)\|(?P<cells>.*)$
  | <tr[^>]*>\s*<td[^>]*>(?P<td>(?s:.*?))</td>(?P<tds>(?s:.*?))</tr>
  | ^[ \t]*(?:(?:[-*+]|\d+\.)[ \t]+)?(?:\*\*|<b>)(?P<bold>.+?)(?:\*\*|</b>)
""", re.M | re.X)
ABSENT = "Not in the dossier"  # what a section says when no finding covers it; one a person fills says "Waiting on <who>"
WRITES = re.compile(r"\b(?:finding add|gap add|output add|dossier brief)\s+(\d+)\b")
URL = re.compile(r"https?://[^\s\"'<>)\]]+")
TRACKING = re.compile(r"(?:pvs|usp|utm_\w+)(?:=|$)", re.I)  # query params that don't change what a link points to
LABEL = "com.casthewiz.pentagon.prism"
APP = Path("/Applications/Pentagon.app")
GIT_HOOKS = ("post-merge", "post-checkout", "post-rewrite")
GIT_HOOK = """#!/bin/sh
# pentagon: on the default branch, rebuild /Applications/Pentagon.app in the background when app/ differs from
# the commit it was last built from
base=$(git symbolic-ref --short refs/remotes/origin/HEAD 2>/dev/null); base=${base#origin/}
[ "$(git symbolic-ref -q HEAD)" = "refs/heads/${base:-main}" ] || exit 0
home="${PENTAGON_HOME:-$HOME/.pentagon}"
git diff --quiet "$(cat "$home/app-commit" 2>/dev/null)" HEAD -- app 2>/dev/null && exit 0
log="$home/app-build.log"; mkdir -p "$home"
nohup PYTHON "$(git rev-parse --show-toplevel)/pentagon.py" app build >> "$log" 2>&1 &
"""


def now(minus=timedelta()):
    return (datetime.now(timezone.utc) - minus).isoformat(timespec="seconds")


def db():
    HOME.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(HOME / "pentagon.db")
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    if "via" not in {r[1] for r in con.execute("pragma table_info(findings)")}:  # databases from before prism
        con.execute("alter table findings add column via text")
    if "structure" not in {r[1] for r in con.execute("pragma table_info(outputs)")}:  # and from before structures
        con.execute("alter table outputs add column structure text")
    # briefs from before outputs lived in dossiers.brief, which stays as it was and is no longer written
    old = ("from dossiers d where brief is not null and not exists "
           "(select 1 from outputs where dossier = d.id and name = 'brief')")
    if con.execute(f"select 1 {old}").fetchone():
        con.execute(f"insert or ignore into outputs (dossier, name, format, body, added) select id, 'brief', 'markdown', brief, created {old}")
        con.commit()
    return con


def dossier(con, id):
    row = con.execute("select * from dossiers where id = ?", (id,)).fetchone()
    if not row:
        sys.exit(f"no dossier {id}")
    return row


def merge(base, over):
    """Later layers win: dicts merge, other values replace, null deletes."""
    out = dict(base)
    for k, v in over.items():
        if v is None:
            out.pop(k, None)
        elif isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = merge(out[k], v)
        else:
            out[k] = v
    return out


def load():
    cfg = {}
    for p in [ROOT / "defaults.json", HOME / "config.json", Path.cwd() / ".pentagon" / "config.json"]:
        if p.exists():
            cfg = merge(cfg, json.loads(p.read_text()))
    return cfg


def secret(name):
    """An environment variable, or on macOS the keychain item `pentagon`/NAME, which launchd runs can read too."""
    if os.environ.get(name) or sys.platform != "darwin":
        return os.environ.get(name)
    r = subprocess.run(["security", "find-generic-password", "-s", "pentagon", "-a", name, "-w"], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else None


def missing(entry):
    req = entry.get("requires", {})
    return ([e for e in req.get("env", []) if not secret(e)]
            + [c for c in req.get("cmd", []) if not shutil.which(c)]
            + [f for f in req.get("file", []) if not Path(f).expanduser().exists()])


def cmd_dossier(a):
    con = db()
    if a.action == "new":
        cur = con.execute("insert into dossiers (topic, created) values (?, ?)", (a.arg, now()))
        con.commit()
        return print(cur.lastrowid)
    if a.action == "list":
        for r in con.execute("select d.id, d.topic, d.created, (select count(*) from findings where dossier = d.id) n "
                             "from dossiers d order by d.id desc"):
            print(f"{r['id']:>4}  {r['created'][:10]}  {r['n']:>3} findings  {r['topic']}")
        return
    if a.action == "brief":
        return add_output(con, a.arg, a.file, "brief", a.format)
    d = dict(dossier(con, a.arg))
    d["outputs"] = [dict(r) for r in con.execute(
        "select name, format, body, added, structure, (select url from published where dossier = o.dossier and output = o.name) published "
        "from outputs o where dossier = ? order by name <> 'brief', name", (a.arg,))]
    d["brief"] = next((o["body"] for o in d["outputs"] if o["name"] == "brief"), None)
    d["findings"] = [dict(r) for r in con.execute("select * from findings where dossier = ? order by source, id", (a.arg,))]
    d["gaps"] = [dict(r) for r in con.execute("select * from gaps where dossier = ? order by source", (a.arg,))]
    d["calls"] = [dict(r) for r in con.execute(
        "select c.tool, c.input, c.at from calls c join links l on l.session = c.session "
        "where l.dossier = ? and c.at >= ? order by c.at", (a.arg, d["created"]))]
    if a.json:
        return print(json.dumps(d, indent=2))
    print(f"# {d['topic']}\n")
    if d["brief"]:
        print(d["brief"].rstrip() + "\n")
    source = None
    for f in d["findings"]:
        if f["source"] != source:
            print(("\n" if source else "") + f"## {f['source']}\n")
            source = f["source"]
        head = f["title"] or f["excerpt"][:60]
        when = f" ({f['at']})" if f["at"] else ""
        print(f"- [{head}]({f['url']}){when}" if f["url"] else f"- {head}{when}")
        if f["title"]:
            print(f"  {f['excerpt']}")
    others = [o for o in d["outputs"] if o["name"] != "brief"]
    if others:
        print("\n## Outputs\n")
        for o in others:
            print(f"- {o['name']} ({o['structure'] or o['format']})" + (f": {o['published']}" if o["published"] else ""))
    if d["gaps"]:
        print("\n## Gaps\n")
        for g in d["gaps"]:
            print(f"- {g['source']}: {g['reason']}")
    if d["calls"]:
        print(f"\n## Calls\n\n{len(d['calls'])} MCP calls: " + ", ".join(sorted({c['tool'] for c in d['calls']})))


def add_output(con, id, file, name, format, structure=None):
    """Attach a file to the dossier as the output of that name, replacing the one it had."""
    dossier(con, id)
    file = Path(file)
    format = format or EXTENSIONS.get(file.suffix.lower())
    if not format:
        sys.exit(f"no format for {file.suffix} files: pass --format {'|'.join(FORMATS)}")
    if structure:
        if name == "brief":
            sys.exit("the brief stays neutral, so other structures can be written from it: give this output another --name")
        if format != "markdown":
            sys.exit(f"only markdown can follow a structure, not {format}")
        read_structure(structure)
    con.execute("insert or replace into outputs (dossier, name, format, body, added, structure) values (?, ?, ?, ?, ?, ?)",
                (id, name, format, file.read_text(encoding="utf-8"), now(), structure))
    con.commit()


def cmd_output(a):
    con = db()
    if a.action == "add":
        return add_output(con, a.id, a.target, a.name or Path(a.target).name, a.format, a.structure)
    dossier(con, a.id)
    out = con.execute("select * from outputs where dossier = ? and name = ?", (a.id, a.target)).fetchone()
    if not out:
        sys.exit(f"dossier {a.id} has no output named {a.target}")
    if a.action == "published":
        return publish(con, a.id, a.target, a.url)
    if a.action == "unpublished":
        con.execute("delete from published where dossier = ? and output = ?", (a.id, a.target))
        return con.commit()
    if not out["structure"]:
        sys.exit(f"{a.target} follows no structure: add it again with --structure")
    problems = check_output(con, read_structure(out["structure"]), out)
    if problems:
        sys.exit("\n".join(problems))
    print(f"{a.target} follows {out['structure']}")


def check_output(con, s, out):
    urls = {r["url"] for r in con.execute("select url from findings where dossier = ? and url is not null", (out["dossier"],))}
    return check(s, out["body"], urls)


def publish(con, id, name, url):
    """Record the page an output was published to. An output has one, so publishing it again updates that page.
    What prism filed from it goes: the dossier can't be evidence for itself."""
    if not URL.fullmatch(url):
        sys.exit(f"{url} is not a URL")
    old = con.execute("select url from published where dossier = ? and output = ?", (id, name)).fetchone()
    if old and page(old["url"]) != page(url):
        sys.exit(f"{name} is already published at {old['url']}: update that page, or withdraw it with `output unpublished`")
    con.execute("insert or replace into published values (?, ?, ?, ?)", (id, name, old["url"] if old else canon(url), now()))
    for table, prisms in (("findings", "via is not null"), ("candidates", "1")):
        ours = [(r["id"],) for r in con.execute(f"select id, url from {table} where dossier = ? and {prisms}", (id,)) if page(r["url"]) == page(url)]
        con.executemany(f"delete from {table} where id = ?", ours)
    con.commit()


def plain(text):
    """Text as compared: no tags or emphasis, straight quotes, single spaces, any case."""
    text = re.sub(r"</?[a-zA-Z][^>]*>|[*`\\]", "", text).translate({0x2018: "'", 0x2019: "'", 0x201c: '"', 0x201d: '"'})
    return " ".join(text.split()).casefold()


def label(text):
    return plain(text).rstrip(": ")


def labels(text):
    """Every place a section label can sit, in order: its label, heading level (7 when it isn't one), and where it
    starts, its content starts, and that must end."""
    text = re.sub(r"^```.*?^```", lambda m: re.sub(r"[^\n]", " ", m.group()), text, flags=re.M | re.S)  # code isn't structure
    found = []
    props = re.match(r"(?:[^\n:#<|*][^\n:]*:.*(?:\n|$))+", text)  # database properties: `Name: value` lines before anything else
    for m in re.finditer(r"^([^\n:]+):(.*)$", props.group() if props else "", re.M):
        found.append((label(m[1]), 7, m.start(), m.start(2), m.end()))
    for m in LABEL_AT.finditer(text, props.end() if props else 0):
        row = "cells" if m["cells"] is not None else "tds" if m["tds"] is not None else None
        name = label(m["heading"] or m["toggle"] or m["cell"] or m["td"] or m["bold"] or "")
        if name:
            found.append((name, len(m["hashes"] or "") or int(m["level"] or 7), m.start(), m.start(row) if row else m.end(),
                          m.end() if row else len(text)))
    return found


def align(sections, found):
    """The most sections that can be matched to labels in order, as {section index: label index}. So one that's missing
    or moved doesn't throw off the ones after it, even where a label repeats."""
    n, m = len(sections), len(found)
    best = [[0] * (m + 1) for _ in range(n + 1)]
    same = [[label(s) == f[0] for f in found] for s, _ in sections]
    for i in reversed(range(n)):
        for j in reversed(range(m)):
            best[i][j] = 1 + best[i + 1][j + 1] if same[i][j] else max(best[i + 1][j], best[i][j + 1])
    i = j = 0
    at = {}
    while i < n and j < m:
        if same[i][j]:
            at[i] = j
            i, j = i + 1, j + 1
        elif best[i + 1][j] >= best[i][j + 1]:
            i += 1
        else:
            j += 1
    return at


def misplaced(sections, found, at):
    spare = {f[0] for j, f in enumerate(found) if j not in at.values()}
    return [f"{'out of order' if label(s) in spare else 'missing'}: {s}" for i, (s, _) in enumerate(sections) if i not in at]


def cells(row):
    return [c.strip() for c in row.strip().strip("|").split("|")]


def parse_structure(text):
    """A structure file as its origin, capture date, sections [(label, who fills it)] and template, with what's wrong with it."""
    head, _, template = text.partition("\n## Template\n")
    parts = dict(re.findall(r"^## (\w+)\n(.*?)(?=^## |\Z)", head, re.M | re.S))
    facts = dict(re.findall(r"^- (origin|captured): *(\S.*)$", parts.get("From", ""), re.M))
    rows = [cells(r) for r in re.findall(r"^\|.*$", parts.get("Sections", ""), re.M)][2:]
    problems = [f"no {k} under From" for k in ("origin", "captured") if k not in facts]
    problems += [f"nothing under {k}" for k, v in (("Sections", rows), ("Publish", parts.get("Publish", "").strip()),
                                                   ("Template", template.strip())) if not v]
    problems += [f"no one fills {r[0]}" for r in rows if len(r) < 2 or not r[1]]
    s = {**facts, "sections": [(r[0], r[1]) for r in rows if len(r) > 1], "template": template.strip()}
    if not problems:
        found = labels(s["template"])
        problems = [f"{p} (in the template)" for p in misplaced(s["sections"], found, align(s["sections"], found))]
    return s, problems


def structure_files():
    return {p.stem: p for p in sorted((HOME / "structures").glob("*.md"))}


def read_structure(name):
    files = structure_files()
    if name not in files:
        sys.exit(f"no structure {name} in {HOME / 'structures'}" + (f": there's {', '.join(files)}" if files else ""))
    s, problems = parse_structure(files[name].read_text(encoding="utf-8"))
    if problems:
        sys.exit(f"structure {name} isn't valid: " + "; ".join(problems))
    return s


def structures(con):
    """Every structure, with the outputs that follow it: by name, those whose file is gone included."""
    all, valid = {}, {}
    for name, path in structure_files().items():
        s, problems = parse_structure(path.read_text(encoding="utf-8"))
        all[name] = {"name": name, "origin": s.get("origin"), "captured": s.get("captured"), "sections": s["sections"],
                     "problems": problems, "outputs": []}
        if not problems:
            valid[name] = s
    for o in con.execute("select o.*, d.topic, p.url published from outputs o join dossiers d on d.id = o.dossier left join published p "
                         "on p.dossier = o.dossier and p.output = o.name where o.structure is not null order by o.dossier desc, o.name"):
        s = all.setdefault(o["structure"], {"name": o["structure"], "origin": None, "captured": None, "sections": [],
                                            "problems": ["its file is gone"], "outputs": []})
        s["outputs"].append({**{k: o[k] for k in ("dossier", "topic", "name", "added", "published")},
                             "problems": check_output(con, valid[s["name"]], o) if s["name"] in valid else None})  # None: nothing to check it against
    return list(all.values())


def cmd_structure(a):
    if a.json:
        return print(json.dumps(structures(db())))
    bad = False
    for name, path in structure_files().items():
        s, problems = parse_structure(path.read_text(encoding="utf-8"))
        bad = bad or bool(problems)
        print(f"{name:16} {s.get('captured', '?'):10}  {s.get('origin', '?')}" + "".join(f"\n  {p}" for p in problems))
    sys.exit(int(bad))


def prompts(template):
    """The template's own text: what isn't a label or a table's header, long enough not to turn up by chance."""
    template = re.sub(r"^```(?s:.*?)^```|^\|.*\n(?=\|[ :|-]+$)", "", template, flags=re.M)
    names = {f[0] for f in labels(template)}
    lines = [c for line in template.splitlines() for c in (cells(line) if line.lstrip().startswith("|") else [line])]
    lines = [plain(re.sub(r"^\s*(?:#+|[-*+>]|\d+\.)\s+", "", line)) for line in lines]
    return [p for p in dict.fromkeys(lines) if len(p) >= 20 and p.rstrip(": ") not in names]


def check(s, body, urls):
    """What keeps an output from following its structure: sections missing or out of order, ones that neither cite a
    finding nor say why not, the template's prompts, and links no finding has. A section someone else fills must say so,
    and may keep its prompts for them."""
    sections, found = s["sections"], labels(body)
    at = align(sections, found)
    problems, matched, theirs = misplaced(sections, found, at), set(at.values()), []
    for i, j in at.items():
        (name, who), (_, level, _, start, end) = sections[i], found[j]
        end = min([end] + [f[2] for k, f in enumerate(found) if k > j and (k in matched or f[1] <= min(level, 6))])
        text = body[start:end]
        if who == "dossier" and not URL.search(text) and plain(ABSENT) not in plain(text):
            problems.append(f"uncited: {name} (cite a finding, or say \"{ABSENT}\")")
        elif who not in ("dossier", "nobody"):
            theirs.append((start, end))
            if plain(f"Waiting on {who}") not in plain(text):
                problems.append(f"not ours to fill: {name} (say \"Waiting on {who}\")")
    for start, end in reversed(sorted(theirs)):
        body = body[:start] + "\n" + body[end:]
    text = plain(body)
    problems += [f"leftover prompt: {p}" for p in prompts(s["template"]) if p in text]
    known = {page(u) for url in urls for u in links_in(url)}
    return problems + [f"not a finding: {u}" for u in dict.fromkeys(links_in(body)) if page(u) not in known]


def cmd_finding(a):
    """Record a finding. One prism already filed at the same URL becomes this one, so a canvass doesn't repeat it."""
    con, a.url = db(), canon(a.url)
    dossier(con, a.id)
    if own(con, a.id, a.url):
        sys.exit(f"{a.url} was published from this dossier, so it can't be evidence for it")
    filed = con.execute("select id from findings where dossier = ? and url = ? and via is not null", (a.id, a.url)).fetchone()
    if filed:
        con.execute("update findings set source = ?, title = ?, excerpt = ?, at = ?, added = ?, via = null where id = ?",
                    (a.source, a.title, a.excerpt, a.at, now(), filed["id"]))
    else:
        filed = {"id": con.execute("insert into findings (dossier, source, title, url, excerpt, at, added) values (?, ?, ?, ?, ?, ?, ?)",
                                   (a.id, a.source, a.title, a.url, a.excerpt, a.at, now())).lastrowid}
    con.commit()
    print(filed["id"])


def cmd_gap(a):
    con = db()
    dossier(con, a.id)
    con.execute("insert into gaps (dossier, source, reason, added) values (?, ?, ?, ?)", (a.id, a.source, a.reason, now()))
    con.commit()


def cmd_hook(a):
    """Before an MCP call: log it, and which dossiers the session writes to, so a dossier shows every call behind
    it. After one: file what it returned about followed topics (ambient capture). Claude Code and Codex send
    session_id, tool_name and tool_response; Grok Build sends conversation_id, names the server apart, and
    returns result_json. Never blocks the agent."""
    h = {}
    try:
        h = json.load(sys.stdin)
        sid = h.get("session_id") or h.get("conversation_id")
        tool = str(h.get("tool_name") or "")
        if h.get("mcp_server_name"):
            tool = f"mcp__{h['mcp_server_name']}__{tool}"
        inp = h.get("tool_input") or {}
        result = next((h[k] for k in ("tool_response", "result_json") if k in h), None)
        con = db()
        if sid and tool.startswith("mcp__"):
            if result is None:
                con.execute("insert into calls (session, tool, input, at) values (?, ?, ?, ?)",
                            (sid, tool, json.dumps(inp)[:2000], now()))
            else:
                ambient(con, sid, tool, result)
        command = h.get("command") or (inp.get("command") if isinstance(inp, dict) else "") or ""
        for id in WRITES.findall(str(command)) if sid else []:
            con.execute("insert or ignore into links (session, dossier) values (?, ?)", (sid, int(id)))
        con.commit()
    except Exception as e:  # a logging hook must never stop the agent
        print(f"pentagon hook: {e}", file=sys.stderr)
    if isinstance(h, dict) and str(h.get("hook_event_name", "")).startswith("before"):
        print(json.dumps({"permission": "allow"}))  # Grok Build waits for a verdict


def matcher(aliases):
    """Any alias as a whole word (plural and possessive too), any case, longest first."""
    words = "|".join(re.escape(a) for a in sorted(aliases, key=len, reverse=True))
    return re.compile(rf"(?<!\w)(?:{words})(?:'?s|es)?(?!\w)", re.I)


def window(text, m, width=160):
    return " ".join(text[max(0, m.start() - width):m.end() + width].split())


def flatten(x):
    """Every string in a tool result, with JSON inside strings unpacked (MCP results nest it)."""
    if isinstance(x, str):
        if x.strip()[:1] in ("[", "{"):
            try:
                return flatten(json.loads(x))
            except ValueError:
                pass
        return [x]
    if isinstance(x, dict):
        x = list(x.values())
    return [t for v in x for t in flatten(v)] if isinstance(x, list) else []


def source_of(sources, tool, url):
    """The configured source a tool or URL belongs to (MCP server names are often ids), else the server name."""
    hay = f"{tool} {url or ''}".lower()
    return next((s for s in sources if s in hay), tool.split("__")[1] if tool.count("__") >= 2 else tool)


def canon(url):
    """The URL without tracking params, so one page filed under two variants dedupes."""
    if not url:
        return url
    u = urlsplit(url)
    return urlunsplit(u._replace(query="&".join(q for q in u.query.split("&") if q and not TRACKING.match(q))))


def links_in(text):
    return [u.rstrip(".,;:") for u in URL.findall(text)]


def page(url):
    """What a URL points to, to compare by: a Notion page has several hosts and slugs but one id."""
    u = urlsplit(url or "")
    id = re.search(r"[0-9a-f]{32}$", u.path.replace("-", ""))
    return id.group() if id and re.search(r"(?:^|\.)notion\.(?:so|com|site)$", u.netloc) else canon(url)


def own(con, dossier, url):
    """Whether the URL is where one of the dossier's outputs was published: citing it would be citing ourselves."""
    return bool(url) and page(url) in {page(r["url"]) for r in con.execute("select url from published where dossier = ?", (dossier,))}


def file_finding(con, dossier, f, via, dry=False):
    """Add a finding unless the dossier has one at the same URL (or, uncited, with the same excerpt)."""
    f = {**f, "url": canon(f.get("url"))}
    key = "url" if f.get("url") else "excerpt"
    if own(con, dossier, f["url"]) or con.execute(f"select 1 from findings where dossier = ? and {key} = ?", (dossier, f[key])).fetchone():
        return False
    if not dry:
        con.execute("insert into findings (dossier, source, title, url, excerpt, at, added, via) values (?, ?, ?, ?, ?, ?, ?, ?)",
                    (dossier, f["source"], f.get("title"), f.get("url"), f["excerpt"], f.get("at"), now(), via))
    return True


def file_candidate(con, dossier, f, dry=False):
    """Add a search hit the alias didn't literally match to the dossier's unsorted bin, once."""
    f = {**f, "url": canon(f["url"])}
    if own(con, dossier, f["url"]) or con.execute(
            "select 1 from findings where dossier = ?1 and url = ?2 union all "
            "select 1 from candidates where dossier = ?1 and url = ?2", (dossier, f["url"])).fetchone():
        return False
    if not dry:
        con.execute("insert into candidates (dossier, source, title, url, excerpt, at, added) values (?, ?, ?, ?, ?, ?, ?)",
                    (dossier, f["source"], f.get("title"), f["url"], f["excerpt"], f.get("at"), now()))
    return True


def ambient(con, sid, tool, result):
    """File each followed alias an MCP result names, cited with the URL nearest it, as an ambient finding.
    Skips dossiers this session writes to itself: a canvass records its own findings."""
    watches = con.execute("select dossier, aliases from watches where dossier not in "
                          "(select dossier from links where session = ?)", (sid,)).fetchall()
    text = "\n".join(flatten(result)) if watches else ""
    if not text:
        return
    sources = load().get("sources", {})
    urls = [(m.start(), m.group().rstrip(".,;:")) for m in URL.finditer(text)]
    text = URL.sub(lambda m: " " * len(m.group()), text)  # an alias in a URL (acme.slack.com) isn't a mention
    for w in watches:
        cited = set()
        for m in matcher(json.loads(w["aliases"])).finditer(text):
            url = min(urls, key=lambda u: abs(u[0] - m.start()))[1] if urls else None
            if url in cited:
                continue
            cited.add(url)
            file_finding(con, w["dossier"], {"source": source_of(sources, tool, url), "url": url,
                                             "excerpt": window(text, m)}, "ambient")
            if len(cited) == 10:  # messy-bun: per-call cap so one huge result can't flood a dossier
                break


def ours(group):
    return any("pentagon.py" in x.get("command", "") and " hook" in x.get("command", "") for x in group.get("hooks", [group]))


def hook_groups(hooks):
    cmd = f"{shlex.quote(sys.executable)} {shlex.quote(str(ROOT / 'pentagon.py'))} hook"
    fill = lambda g: {**g, "hooks": [fill(x) for x in g["hooks"]]} if "hooks" in g else {**g, "command": cmd}
    return {event: [fill(g) for g in groups] for event, groups in hooks["events"].items()}


def read_settings(path):
    try:
        return json.loads(path.read_text()) if path.exists() else {}
    except ValueError as e:
        sys.exit(f"{path}: {e}; fix it before installing hooks")


def hooks_installed(hooks):
    on = read_settings(Path(hooks["settings"]).expanduser()).get("hooks", {})
    return all([g for g in on.get(e, []) if ours(g)] == groups for e, groups in hook_groups(hooks).items())


def install_hooks(hooks):
    """Replace pentagon's own hook groups in the host's settings; leave every other hook alone."""
    path = Path(hooks["settings"]).expanduser()
    settings = {**hooks.get("init", {}), **read_settings(path)}
    on = settings.setdefault("hooks", {})
    for event, groups in hook_groups(hooks).items():
        on[event] = [g for g in on.get(event, []) if not ours(g)] + groups
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings, indent=2) + "\n")
    return path


def skills():
    return sorted(p.parent for p in (ROOT / "skills").glob("*/SKILL.md"))


def link(target, src):
    """Point target at src, unless target is something that isn't a link."""
    if target.is_symlink():
        target.unlink()
    elif target.exists():
        return print(f"  skipped {target}: exists and isn't a link")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.symlink_to(src)


def cmd_install(a):
    link(HOME / "repo", ROOT)  # skills read sources/ through ~/.pentagon/repo, wherever the checkout lives
    for name, host in load()["hosts"].items():
        if missing(host):
            print(f"{name}: not here, skipped")
            continue
        dest = Path(host["skills"]).expanduser()
        for s in skills():
            link(dest / s.name, s)
        print(f"{name}: {len(skills())} skills → {dest}")
        if host.get("hooks"):
            print(f"  hooks → {install_hooks(host['hooks'])}" + (f" ({host['hooks']['note']})" if host["hooks"].get("note") else ""))


def cmd_doctor(a):
    cfg = load()
    print("hosts")
    for name, host in cfg["hosts"].items():
        dest = Path(host["skills"]).expanduser()
        linked = all((dest / s.name).resolve() == s for s in skills())
        hooks = "" if missing(host) or not host.get("hooks") else \
            " · hooks " + ("installed" if hooks_installed(host["hooks"]) else "not installed (run install)")
        print(f"  {name:12} " + ("not here" if missing(host) else "linked" if linked else "not linked (run install)") + hooks)
    print("sources")
    for name, src in cfg["sources"].items():
        m = missing(src)
        sweeps = "" if not src.get("sweep") else " · sweep " + ("ready" if secret(src["sweep"]["token"]) else f"needs {src['sweep']['token']}")
        print(f"  {name:12} " + (f"missing {', '.join(m)}" if m else f"agent-confirm ({src['via']})" if src.get("via") else "ready") + sweeps)
    print("classifiers")
    for name, c in cfg.get("classifiers", {}).items():
        m = missing(c)
        print(f"  {name:12} " + (f"missing {', '.join(m)}" if m else "ready") + (" · in use" if name == cfg["prism"].get("classifier") else ""))
    built = (HOME / "app-commit").read_text().strip() if (HOME / "app-commit").exists() else ""
    head = git("rev-parse", "HEAD")
    print("app\n  " + (f"not in {APP.parent} (app install)" if not APP.exists() else
                       f"built from {built[:7] or 'an unknown commit'}" + ("" if built == head else f", checkout at {head[:7]} (app build)"))
          + (" · rebuilds on pull" if git_hooks_installed(ROOT) else " · no auto-rebuild (app install)"))
    n = db().execute("select count(*) from watches").fetchone()[0]
    print(f"prism\n  {n} followed · " + ("scheduled" if plist().exists() else "not scheduled (prism install)"))


def module(path):
    p = Path(path).expanduser()
    spec = importlib.util.spec_from_file_location(p.stem, p if p.is_absolute() else ROOT / p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def cmd_prism(a):
    {"follow": follow, "unfollow": unfollow, "list": watch_list, "sweep": sweep, "classify": classify,
     "run": lambda a: (sweep(a), classify(a)), "install": schedule, "uninstall": unschedule}[a.action](a)


def follow(a):
    con = db()
    d = dossier(con, a.arg)
    every = a.every or load()["prism"]["every_minutes"]
    con.execute("insert into watches (dossier, aliases, every, since) values (?, ?, ?, ?) on conflict (dossier) "
                "do update set aliases = excluded.aliases, every = excluded.every",
                (a.arg, json.dumps(a.alias or [d["topic"]]), every, now()))
    con.commit()


def unfollow(a):
    con = db()
    con.execute("delete from watches where dossier = ?", (a.arg,))
    con.execute("delete from cursors where dossier = ?", (a.arg,))
    con.commit()


def watch_list(a):
    for w in db().execute("select w.*, d.topic from watches w join dossiers d on d.id = w.dossier order by w.dossier"):
        swept = (w["last_swept"] or "never")[:16].replace("T", " ")
        print(f"{w['dossier']:>4}  every {w['every']:>4} min  swept {swept:16}  {w['topic']}: {', '.join(json.loads(w['aliases']))}")


def sweep(a):
    """Search each due watch's aliases in every source with a sweep module, from that source's cursor. A literal
    alias match becomes a finding; any other hit goes to the dossier's unsorted bin. Stops at the item budget,
    leaving the cursors it didn't reach, so the next sweep picks up there. A source that returns a full page has more:
    its cursor moves only to the newest hit it returned (modules return the oldest hits first)."""
    cfg = load()
    prism, con = cfg["prism"], db()
    budget, used = prism["budget"]["items_per_sweep"], 0
    if not a.estimate:
        con.execute("delete from candidates where added < ?", (now(timedelta(days=prism["budget"]["unsorted_ttl_days"])),))
        con.commit()
    ready = {}
    for name, src in cfg["sources"].items():
        if src.get("sweep"):
            token = secret(src["sweep"]["token"])
            if token:
                ready[name] = (module(src["sweep"]["module"]), token)
            else:
                print(f"{name}: skipped, no {src['sweep']['token']}")
    due = con.execute("select w.*, d.topic from watches w join dossiers d on d.id = w.dossier where w.last_swept is null "
                      "or julianday('now') - julianday(w.last_swept) >= w.every / 1440.0").fetchall()
    for w in due:
        aliases = json.loads(w["aliases"])
        hit = matcher(aliases)
        print(f"{w['topic']}")
        for name, (mod, token) in ready.items():
            if used >= budget:
                return print(f"stopped at the {budget}-item budget (prism.budget.items_per_sweep); the rest waits for the next sweep")
            cur = con.execute("select at from cursors where dossier = ? and source = ?", (w["dossier"], name)).fetchone()
            since = cur["at"] if cur else now(timedelta(days=prism["lookback_days"]))
            started = now(timedelta(minutes=10))  # search indexes lag: the next sweep looks at the last ten minutes again
            limit = min(budget - used, 100)  # no source's API pages past 100, so a short page means nothing was left out
            try:
                items = sorted(mod.search(aliases, since, limit, token), key=lambda it: it["at"])[:limit]
            except Exception as e:  # one source failing leaves its cursor for the next sweep
                print(f"  {name}: failed, {e}", file=sys.stderr)
                continue
            used += len(items)
            found = unsorted = 0
            for it in items:  # modules return whole texts; findings keep the words around the match
                m = hit.search(it["excerpt"])
                it = {**it, "source": name, "excerpt": window(it["excerpt"], m) if m else it["excerpt"][:320]}
                if m or hit.search(it.get("title") or ""):
                    found += file_finding(con, w["dossier"], it, "sweep", a.estimate)
                elif it.get("url"):
                    unsorted += file_candidate(con, w["dossier"], it, a.estimate)
            print(f"  {name}: {len(items)} hits, {found} new findings, {unsorted} unsorted")
            if not a.estimate:  # a source's hits and its cursor land together
                cursor = items[-1]["at"] if len(items) == limit else started
                con.execute("insert into cursors values (?, ?, ?) on conflict do update set at = excluded.at", (w["dossier"], name, cursor))
                con.commit()
        if not a.estimate:
            con.execute("update watches set last_swept = ? where dossier = ?", (now(), w["dossier"]))
            con.commit()
    if a.estimate:
        pending = con.execute("select count(*) from candidates where classified is null").fetchone()[0]
        print(f"estimate only, nothing written; {pending} unsorted waiting for a classifier")


def classify(a):
    """Ask the configured classifier whether each unsorted hit is really about its dossier's topic, within the daily
    budget. Yes becomes a finding; no stays out of sight until the unsorted bin expires."""
    cfg = load()
    name = cfg["prism"].get("classifier")
    if not name:
        return print("no classifier set (prism.classifier in config): unsorted hits wait for you in the app")
    c = cfg["classifiers"][name]
    if missing(c):
        return print(f"classifier {name}: missing {', '.join(missing(c))}")
    con = db()
    done = con.execute("select count(*) from candidates where classified >= date('now')").fetchone()[0]
    left = cfg["prism"]["budget"]["classify_items_per_day"] - done
    rows = [dict(r) for r in con.execute(
        "select c.*, d.topic, w.aliases from candidates c join dossiers d on d.id = c.dossier "
        "left join watches w on w.dossier = c.dossier where c.classified is null order by c.id limit ?", (max(left, 0),))]
    if a.estimate:
        return print(f"would classify {len(rows)} unsorted hits with {name} ({left} left of today's budget)")
    classifier, size = module(c["module"]), c.get("batch", 25)
    for i in range(0, len(rows), size):
        batch = rows[i:i + size]
        for r in batch:
            r["aliases"] = json.loads(r["aliases"] or "[]")
        try:
            yes = classifier.classify(batch, c)
        except Exception as e:
            return print(f"classifier {name} failed, unsorted hits kept: {e}", file=sys.stderr)
        for n, r in enumerate(batch, 1):
            if n in yes:
                file_finding(con, r["dossier"], r, "classify")
            con.execute("update candidates set classified = ?, relevant = ? where id = ?", (now(), int(n in yes), r["id"]))
        con.commit()
        print(f"classified {len(batch)}: {len(yes)} about their topic")


def plist():
    return Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"


def schedule(a):
    """Run `prism run` from launchd every few minutes; each watch's own interval decides whether it's due."""
    if sys.platform != "darwin":
        sys.exit("prism install schedules with launchd (macOS); elsewhere run `pentagon.py prism run` from cron")
    unschedule(a)
    plist().parent.mkdir(parents=True, exist_ok=True)
    plist().write_bytes(plistlib.dumps({
        "Label": LABEL, "ProgramArguments": [sys.executable, str(ROOT / "pentagon.py"), "prism", "run"],
        "StartInterval": load()["prism"]["tick_minutes"] * 60, "RunAtLoad": True,
        "EnvironmentVariables": {"PENTAGON_HOME": str(HOME), "PATH": os.environ.get("PATH", "/usr/bin:/bin")},
        "StandardOutPath": str(HOME / "prism.log"), "StandardErrorPath": str(HOME / "prism.log")}))
    subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(plist())], check=True)
    print(f"prism sweeps every {load()['prism']['tick_minutes']} min → {HOME / 'prism.log'}")


def unschedule(a):
    if sys.platform == "darwin":
        subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"], capture_output=True)
    plist().unlink(missing_ok=True)


def git(*args, cwd=ROOT):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True).stdout.strip()


def git_hooks_dir(repo):
    return Path(repo) / git("rev-parse", "--git-path", "hooks", cwd=repo)


def cmd_app(a):
    {"build": app_build, "install": app_install, "uninstall": app_uninstall}[a.action](a)


def app_build(a):
    """Build Pentagon.app from this checkout and put it in /Applications, reopening it if it was open. One build at a
    time: a pull can fire two hooks, and the second finds the app already built."""
    HOME.mkdir(parents=True, exist_ok=True)
    lock = open(HOME / "app-build.lock", "w")
    fcntl.flock(lock, fcntl.LOCK_EX)
    head = git("rev-parse", "HEAD")
    current = APP.exists() and (HOME / "app-commit").exists() and (HOME / "app-commit").read_text().strip() == head
    if current and not git("status", "--porcelain", "--", "app"):
        return print(f"{now()} {APP} is already at {head[:7]}")
    print(f"{now()} building Pentagon.app at {head[:7]}", flush=True)
    db().close()  # the app only reads, so bring the schema up to the one it expects
    env = {**os.environ, "PATH": f"{Path.home() / '.cargo/bin'}:{os.environ.get('PATH', '')}"}  # git GUIs and launchd lack it
    subprocess.run(["cargo", "tauri", "build", "--bundles", "app"], cwd=ROOT / "app", env=env, check=True)
    running = subprocess.run(["pgrep", "-x", "pentagon-app"], capture_output=True).returncode == 0
    if running:
        subprocess.run(["osascript", "-e", 'quit app "Pentagon"'], capture_output=True)
        for _ in range(50):
            if subprocess.run(["pgrep", "-x", "pentagon-app"], capture_output=True).returncode:
                break
            subprocess.run(["sleep", "0.1"])
    new = APP.with_name("Pentagon.app.new")
    shutil.rmtree(new, ignore_errors=True)
    subprocess.run(["ditto", str(ROOT / "app/target/release/bundle/macos/Pentagon.app"), str(new)], check=True)
    shutil.rmtree(APP, ignore_errors=True)
    new.rename(APP)
    (HOME / "app-commit").write_text(head)
    if running:
        subprocess.run(["open", str(APP)])
    print(f"{now()} {APP} is at {head[:7]}" + (", reopened" if running else ""))


def install_git_hooks(repo):
    """Add pentagon's rebuild hook to the repo's git hooks, leaving any hook that isn't pentagon's alone."""
    hooks = git_hooks_dir(repo)
    hooks.mkdir(parents=True, exist_ok=True)
    for name in GIT_HOOKS:
        path = hooks / name
        if path.exists() and not our_git_hook(path):
            print(f"  skipped {path}: a hook that isn't pentagon's is there; call `pentagon.py app build` from it")
            continue
        path.write_text(GIT_HOOK.replace("PYTHON", shlex.quote(sys.executable)))
        path.chmod(0o755)


def our_git_hook(path):
    return "# pentagon:" in path.read_text()


def git_hooks_installed(repo):
    return all(p.exists() and our_git_hook(p) for p in (git_hooks_dir(repo) / n for n in GIT_HOOKS))


def app_install(a):
    install_git_hooks(ROOT)
    print(f"Pentagon.app rebuilds when {ROOT}'s default branch picks up changes to app/ (log: {HOME / 'app-build.log'})")
    app_build(a)


def app_uninstall(a):
    for p in (git_hooks_dir(ROOT) / n for n in GIT_HOOKS):
        if p.exists() and our_git_hook(p):
            p.unlink()


def main():
    p = argparse.ArgumentParser(prog="pentagon.py", description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("dossier")
    d.add_argument("action", choices=["new", "list", "show", "brief"])
    d.add_argument("arg", nargs="?", help="topic for new, dossier id otherwise")
    d.add_argument("file", nargs="?", help="file for brief")
    d.add_argument("--format", choices=FORMATS, help="the brief's format; default: from its extension")
    d.add_argument("--json", action="store_true")
    d.set_defaults(fn=cmd_dossier)
    o = sub.add_parser("output", help="attach a file to a dossier, check it follows its structure, record where it was published")
    o.add_argument("action", choices=["add", "check", "published", "unpublished"])
    o.add_argument("id", type=int)
    o.add_argument("target", help="the file for add, the output's name otherwise")
    o.add_argument("url", nargs="?", help="the page for published")
    o.add_argument("--structure", help="the structure it follows, from `structure list`")
    o.add_argument("--name", help="default: the file's name; `brief` is the dossier's brief")
    o.add_argument("--format", choices=FORMATS, help="default: from the extension; none means markdown")
    o.set_defaults(fn=cmd_output)
    st = sub.add_parser("structure", help="document structures in ~/.pentagon/structures (see structures/CONTRACT.md)")
    st.add_argument("action", choices=["list"])
    st.add_argument("--json", action="store_true", help="with their sections and the outputs that follow them")
    st.set_defaults(fn=cmd_structure)
    f = sub.add_parser("finding")
    f.add_argument("action", choices=["add"])
    f.add_argument("id", type=int)
    f.add_argument("--source", required=True)
    f.add_argument("--excerpt", required=True)
    f.add_argument("--url")
    f.add_argument("--title")
    f.add_argument("--at", help="when the source said it")
    f.set_defaults(fn=cmd_finding)
    g = sub.add_parser("gap")
    g.add_argument("action", choices=["add"])
    g.add_argument("id", type=int)
    g.add_argument("--source", required=True)
    g.add_argument("--reason", required=True)
    g.set_defaults(fn=cmd_gap)
    w = sub.add_parser("prism", help="follow dossiers and keep them current")
    w.add_argument("action", choices=["follow", "unfollow", "list", "sweep", "classify", "run", "install", "uninstall"])
    w.add_argument("arg", nargs="?", type=int, help="dossier id for follow and unfollow")
    w.add_argument("--alias", action="append", help="a name the topic goes by (repeat); default: the topic")
    w.add_argument("--every", type=int, help="minutes between sweeps of this dossier")
    w.add_argument("--estimate", action="store_true", help="count what a sweep or classify would do, write nothing")
    w.set_defaults(fn=cmd_prism)
    ap = sub.add_parser("app", help="the desktop app in /Applications")
    ap.add_argument("action", choices=["build", "install", "uninstall"])
    ap.set_defaults(fn=cmd_app)
    sub.add_parser("install").set_defaults(fn=cmd_install)
    sub.add_parser("doctor").set_defaults(fn=cmd_doctor)
    sub.add_parser("hook").set_defaults(fn=cmd_hook)
    sub.add_parser("config").set_defaults(fn=lambda a: print(json.dumps(load(), indent=2)))
    a = p.parse_args()
    if a.cmd == "dossier" and a.action != "list" and not a.arg:
        p.error(f"dossier {a.action} needs " + ("a topic" if a.action == "new" else "an id"))
    if a.cmd == "prism" and a.action in ("follow", "unfollow") and a.arg is None:
        p.error(f"prism {a.action} needs a dossier id")
    if a.cmd == "dossier" and a.action == "brief" and not a.file:
        p.error("dossier brief needs a file")
    if a.cmd == "output" and (a.action == "published") != bool(a.url):
        p.error("output published needs the page's URL" if not a.url else f"output {a.action} takes no URL")
    a.fn(a)


if __name__ == "__main__":
    main()
