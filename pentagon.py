#!/usr/bin/env python3
"""pentagon: gather intelligence on a topic from every source an agent can reach, into cited dossiers.

  pentagon.py dossier new TOPIC | list | show ID [--json] | brief ID FILE
  pentagon.py finding add ID --source S --excerpt TEXT [--url U] [--title T] [--at WHEN]
  pentagon.py gap add ID --source S --reason TEXT
  pentagon.py install | doctor | config
  pentagon.py hook          (run by the agent host before each tool call, payload on stdin)
"""
import argparse
import json
import os
import re
import shlex
import shutil
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
HOME = Path(os.environ.get("PENTAGON_HOME", "~/.pentagon")).expanduser()

SCHEMA = """
create table if not exists dossiers (id integer primary key, topic text not null, created text not null, brief text);
create table if not exists findings (id integer primary key, dossier integer not null references dossiers(id),
  source text not null, title text, url text, excerpt text not null, at text, added text not null);
create table if not exists gaps (id integer primary key, dossier integer not null references dossiers(id),
  source text not null, reason text not null, added text not null);
create table if not exists calls (id integer primary key, session text not null, tool text not null, input text, at text not null);
create table if not exists links (session text not null, dossier integer not null, primary key (session, dossier));
"""
WRITES = re.compile(r"\b(?:finding add|gap add|dossier brief)\s+(\d+)\b")


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def db():
    HOME.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(HOME / "pentagon.db")
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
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


def missing(entry):
    req = entry.get("requires", {})
    return ([e for e in req.get("env", []) if not os.environ.get(e)]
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
        dossier(con, a.arg)
        con.execute("update dossiers set brief = ? where id = ?", (Path(a.file).read_text(), a.arg))
        con.commit()
        return
    d = dict(dossier(con, a.arg))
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
    if d["gaps"]:
        print("\n## Gaps\n")
        for g in d["gaps"]:
            print(f"- {g['source']}: {g['reason']}")
    if d["calls"]:
        print(f"\n## Calls\n\n{len(d['calls'])} MCP calls: " + ", ".join(sorted({c['tool'] for c in d['calls']})))


def cmd_finding(a):
    con = db()
    dossier(con, a.id)
    cur = con.execute("insert into findings (dossier, source, title, url, excerpt, at, added) values (?, ?, ?, ?, ?, ?, ?)",
                      (a.id, a.source, a.title, a.url, a.excerpt, a.at, now()))
    con.commit()
    print(cur.lastrowid)


def cmd_gap(a):
    con = db()
    dossier(con, a.id)
    con.execute("insert into gaps (dossier, source, reason, added) values (?, ?, ?, ?)", (a.id, a.source, a.reason, now()))
    con.commit()


def cmd_hook(a):
    """Log MCP calls, and which dossiers a session writes to, so a dossier shows every call behind it.
    Claude Code and Codex send session_id and tool_name; Grok Build sends conversation_id, and its
    beforeMCPExecution names the server apart. Never blocks the agent."""
    h = {}
    try:
        h = json.load(sys.stdin)
        sid = h.get("session_id") or h.get("conversation_id")
        tool = str(h.get("tool_name") or "")
        if h.get("mcp_server_name"):
            tool = f"mcp__{h['mcp_server_name']}__{tool}"
        inp = h.get("tool_input") or {}
        con = db()
        if sid and tool.startswith("mcp__"):
            con.execute("insert into calls (session, tool, input, at) values (?, ?, ?, ?)",
                        (sid, tool, json.dumps(inp)[:2000], now()))
        command = h.get("command") or (inp.get("command") if isinstance(inp, dict) else "") or ""
        for id in WRITES.findall(str(command)) if sid else []:
            con.execute("insert or ignore into links (session, dossier) values (?, ?)", (sid, int(id)))
        con.commit()
    except Exception as e:  # a logging hook must never stop the agent
        print(f"pentagon hook: {e}", file=sys.stderr)
    if isinstance(h, dict) and str(h.get("hook_event_name", "")).startswith("before"):
        print(json.dumps({"permission": "allow"}))  # Grok Build waits for a verdict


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
        print(f"  {name:12} " + (f"missing {', '.join(m)}" if m else f"agent-confirm ({src['via']})" if src.get("via") else "ready"))


def main():
    p = argparse.ArgumentParser(prog="pentagon.py", description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("dossier")
    d.add_argument("action", choices=["new", "list", "show", "brief"])
    d.add_argument("arg", nargs="?", help="topic for new, dossier id otherwise")
    d.add_argument("file", nargs="?", help="markdown file for brief")
    d.add_argument("--json", action="store_true")
    d.set_defaults(fn=cmd_dossier)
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
    sub.add_parser("install").set_defaults(fn=cmd_install)
    sub.add_parser("doctor").set_defaults(fn=cmd_doctor)
    sub.add_parser("hook").set_defaults(fn=cmd_hook)
    sub.add_parser("config").set_defaults(fn=lambda a: print(json.dumps(load(), indent=2)))
    a = p.parse_args()
    if a.cmd == "dossier" and a.action != "list" and not a.arg:
        p.error(f"dossier {a.action} needs " + ("a topic" if a.action == "new" else "an id"))
    if a.cmd == "dossier" and a.action == "brief" and not a.file:
        p.error("dossier brief needs a file")
    a.fn(a)


if __name__ == "__main__":
    main()
