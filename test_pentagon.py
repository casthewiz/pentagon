import importlib.util
import json
import os
import sqlite3
import re
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SECTIONS = ["Handles", "Requires", "Search", "Record", "Gaps"]


def load(path):
    spec = importlib.util.spec_from_file_location(Path(path).stem, ROOT / path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


FAKE_SOURCE = """
import json, os
def search(terms, since, limit, token):
    assert token == "t0ken"
    if os.environ.get("FAKE_FAIL"):
        raise RuntimeError("down")
    with open(os.environ["FAKE_LOG"], "a") as f:
        f.write(json.dumps([terms, since, limit]) + "\\n")
    return [{"title": "Acme rollout paused", "url": "https://x/1", "excerpt": "data fix first", "at": "2026-12-01"},
            {"title": "infra sync", "url": "https://x/2", "excerpt": "the customer's migration", "at": "2026-12-01"},
            {"title": "no link", "excerpt": "nothing", "at": "2026-12-01"}][:limit]
"""


class Pentagon(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.env = {**os.environ, "PENTAGON_HOME": str(self.tmp / "home"), "HOME": str(self.tmp)}
        for k in ("SLACK_USER_TOKEN", "NOTION_TOKEN", "LINEAR_API_KEY"):
            self.env.pop(k, None)

    def project_config(self, cfg):
        (self.tmp / ".pentagon").mkdir(exist_ok=True)
        (self.tmp / ".pentagon" / "config.json").write_text(json.dumps(cfg))

    def sql(self, q, *args):
        con = sqlite3.connect(self.tmp / "home" / "pentagon.db")
        rows = con.execute(q, args).fetchall()
        con.commit()
        con.close()
        return rows

    def run_p(self, *args, ok=True):
        r = subprocess.run([sys.executable, str(ROOT / "pentagon.py"), *args], env=self.env, cwd=self.tmp,
                           capture_output=True, text=True)
        if ok:
            self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def test_dossier_round_trip(self):
        id = self.run_p("dossier", "new", "Acme rollout").stdout.strip()
        self.run_p("finding", "add", id, "--source", "slack", "--title", "#eng: paused", "--url", "https://x/1",
                   "--excerpt", "pausing for the data fix", "--at", "2026-12-01")
        self.run_p("gap", "add", id, "--source", "zoom", "--reason", "no Zoom MCP connected")
        brief = self.tmp / "brief.md"
        brief.write_text("Paused pending a data fix.")
        self.run_p("dossier", "brief", id, str(brief))
        d = json.loads(self.run_p("dossier", "show", id, "--json").stdout)
        self.assertEqual(d["topic"], "Acme rollout")
        self.assertEqual(d["brief"], "Paused pending a data fix.")
        self.assertEqual([(f["source"], f["url"]) for f in d["findings"]], [("slack", "https://x/1")])
        self.assertEqual([(g["source"], g["reason"]) for g in d["gaps"]], [("zoom", "no Zoom MCP connected")])
        md = self.run_p("dossier", "show", id).stdout
        self.assertIn("- [#eng: paused](https://x/1) (2026-12-01)", md)
        self.assertIn("- zoom: no Zoom MCP connected", md)
        self.assertIn("Acme rollout", self.run_p("dossier", "list").stdout)

    def test_outputs(self):
        id = self.run_p("dossier", "new", "Acme").stdout.strip()
        body = "<b>not</b> what the **contents** look like"
        def add(file, *args, ok=True):
            (self.tmp / file).write_text(body)
            return self.run_p("output", "add", id, file, *args, ok=ok)
        for file, format in {"a.md": "markdown", "b.markdown": "markdown", "c.HTML": "html", "d.htm": "html", "e.txt": "text",
                             "f": "markdown"}.items():
            add(file)
            self.assertEqual(self.sql("select format, body from outputs where name = ?", file), [(format, body)], file)
        r = add("g.csv", ok=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("--format markdown|html|text", r.stderr)
        self.assertEqual(self.sql("select count(*) from outputs"), [(6,)])
        add("g.csv", "--format", "text", "--name", "a.md")  # same name: replaces a.md's
        self.assertEqual(self.sql("select format from outputs where name = 'a.md'"), [("text",)])
        self.assertEqual(self.sql("select count(*) from outputs"), [(6,)])
        add("a.html")  # beside a.md, not over it
        self.assertEqual(self.sql("select count(*) from outputs"), [(7,)])
        self.assertIsNone(json.loads(self.run_p("dossier", "show", id, "--json").stdout)["brief"])

        (self.tmp / "report.html").write_text("<h1>Brief</h1>")
        self.run_p("dossier", "brief", id, "report.html")
        d = json.loads(self.run_p("dossier", "show", id, "--json").stdout)
        self.assertEqual((d["brief"], d["outputs"][0]["name"], d["outputs"][0]["format"]), ("<h1>Brief</h1>", "brief", "html"))
        self.assertIn("- c.HTML (html)", self.run_p("dossier", "show", id).stdout)
        self.assertNotEqual(self.run_p("output", "add", "99", "a.md", ok=False).returncode, 0)

        payload = {"session_id": "s1", "tool_name": "Bash", "tool_input": {"command": f"pentagon.py output add {id} a.md"}}
        subprocess.run([sys.executable, str(ROOT / "pentagon.py"), "hook"], input=json.dumps(payload), env=self.env, text=True, check=True)
        self.assertEqual(self.sql("select session, dossier from links"), [("s1", int(id))])

    def structure(self, name="record", edit=lambda s: s):
        """The contract's own example, kept as a structure."""
        example = re.search(r"^````markdown\n(.*?)^````$", (ROOT / "structures" / "CONTRACT.md").read_text(), re.M | re.S)[1]
        path = self.tmp / "home" / "structures" / f"{name}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(edit(example))

    def test_structure_list(self):
        self.assertEqual(self.run_p("structure", "list").stdout, "")
        self.structure()
        self.assertRegex(self.run_p("structure", "list").stdout, r"^record +2026-12-28  https://example.com/templates/decision\n$")
        for edit, problem in {
            lambda s: s.replace("- origin:", "- from:"): "no origin under From",
            lambda s: s.replace("## Publish", "## Later"): "nothing under Publish",
            lambda s: s.partition("## Template")[0]: "nothing under Template",
            lambda s: s.replace("| Pros | dossier |", "| Pros | |"): "no one fills Pros",
            lambda s: s.replace("| Pros | dossier |", "| Cons | dossier |"): "missing: Cons",
            # a label's words in prose, or as part of a longer heading, aren't the label
            lambda s: s.replace("| Pros | dossier |", "| needed now | dossier |"): "missing: needed now",
            lambda s: s.replace("**Pros**\n", "The Pros\n"): "missing: Pros",
            lambda s: s.replace("\n## Context\n", "\n## Context and history\n"): "missing: Context",
            lambda s: s.replace("| Status | dossier |\n", "").replace("| Context |", "| Status | dossier |\n| Context |"): "out of order: ",
        }.items():
            self.structure("broken", edit)
            r = self.run_p("structure", "list", ok=False)
            self.assertEqual(r.returncode, 1)
            self.assertIn(f"  {problem}", r.stdout)
            self.assertIn("record ", r.stdout)

    GOOD = """Status: Not in the dossier

| Field | Value |
| --- | --- |
| Driver | Waiting on Product. Who is driving the decision? |

## CONTEXT
Paused on the data fix ([Slack](https://x/1)).

### An extra section
Not one the template has.

## **Options**

**Pros:** cheap ([Notion](https://app.notion.com/p/Costs-0123456789abcdef0123456789abcdef?pvs=4))

## Decision
Waiting on Approver
"""

    def output(self, id, body, *args, ok=True):
        (self.tmp / "doc.md").write_text(body)
        return self.run_p("output", "add", id, "doc.md", "--structure", "record", *args, ok=ok)

    def test_output_structure(self):
        id = self.run_p("dossier", "new", "Acme").stdout.strip()
        self.assertIn("no structure record", self.output(id, "x", ok=False).stderr)
        self.structure(edit=lambda s: s.replace("## Publish", "## Later"))
        self.assertIn("isn't valid", self.output(id, "x", ok=False).stderr)
        self.structure()
        self.assertIn("stays neutral", self.output(id, "x", "--name", "brief", ok=False).stderr)
        self.assertIn("only markdown", self.output(id, "x", "--format", "html", ok=False).stderr)
        self.assertEqual(self.sql("select count(*) from outputs"), [(0,)])
        self.output(id, self.GOOD)
        self.assertEqual(self.sql("select name, format, structure from outputs"), [("doc.md", "markdown", "record")])
        self.assertIn("- doc.md (record)", self.run_p("dossier", "show", id).stdout)
        self.run_p("output", "add", id, "doc.md")  # replaced by one that follows nothing
        self.assertIn("follows no structure", self.run_p("output", "check", id, "doc.md", ok=False).stderr)
        self.assertIn("no output named nope", self.run_p("output", "check", id, "nope", ok=False).stderr)

    def test_output_check(self):
        id = self.run_p("dossier", "new", "Acme").stdout.strip()
        self.structure()
        for url in ("https://x/1", "https://www.notion.so/0123456789abcdef0123456789abcdef"):
            self.run_p("finding", "add", id, "--source", "s", "--url", url, "--excerpt", "x")
        self.output(id, self.GOOD)
        self.assertEqual(self.run_p("output", "check", id, "doc.md").stdout, "doc.md follows record\n")
        for old, new, problems in [
            ("## CONTEXT\n", "", ["missing: Context"]),  # and only that: the later sections still match
            ("Status: Not in the dossier\n", "", ["missing: Status"]),
            ("## CONTEXT\n", "The context\n", ["missing: Context"]),
            ("([Slack](https://x/1))", "", ['uncited: Context (cite a finding, or say "Not in the dossier")']),
            # a link in an extra section, or in the next one's heading, isn't Context's
            ("([Slack](https://x/1)).\n\n### An extra section", ".\n\n## [Extra](https://x/1)",
             ['uncited: Context (cite a finding, or say "Not in the dossier")']),
            ("https://x/1", "https://x/2", ["not a finding: https://x/2"]),
            ("Waiting on Approver", "Go ahead (https://x/1)", ['not ours to fill: Decision (say "Waiting on Approver")']),
            ("Paused", "*Why is this decision needed now?* Paused", ["leftover prompt: why is this decision needed now?"]),
            ("## Decision\nWaiting on Approver\n", "", ["missing: Decision"]),
        ]:
            self.assertIn(old, self.GOOD)
            self.output(id, self.GOOD.replace(old, new))
            r = self.run_p("output", "check", id, "doc.md", ok=False)
            self.assertEqual((r.returncode, r.stderr.splitlines()), (1, problems), new)
        moved = "## Decision\nWaiting on Approver\n"
        self.output(id, self.GOOD.replace(moved, "").replace("## CONTEXT", moved + "\n## CONTEXT"))
        self.assertEqual(self.run_p("output", "check", id, "doc.md", ok=False).stderr, "out of order: Decision\n")

    def test_structures_and_their_outputs(self):
        for name in ("record", "unused", "gone"):
            self.structure(name)
        self.structure("broken", lambda s: s.replace("- origin:", "- from:"))
        a, b = (self.run_p("dossier", "new", t).stdout.strip() for t in ("Acme", "Globex"))
        for id in (a, b):
            self.output(id, self.GOOD, "--name", "adr")
        self.run_p("finding", "add", a, "--source", "s", "--url", "https://x/1", "--excerpt", "x")
        self.run_p("output", "published", a, "adr", "https://x/page")
        self.run_p("output", "add", a, "doc.md", "--name", "old", "--structure", "gone")
        (self.tmp / "home" / "structures" / "gone.md").unlink()
        got = {s["name"]: s for s in json.loads(self.run_p("structure", "list", "--json").stdout)}
        self.assertEqual({n: s["problems"] for n, s in got.items()},
                         {"broken": ["no origin under From"], "record": [], "unused": [], "gone": ["its file is gone"]})
        self.assertEqual((got["record"]["origin"], got["record"]["sections"][1]), ("https://example.com/templates/decision", ["Driver", "Product"]))
        notion = "not a finding: https://app.notion.com/p/Costs-0123456789abcdef0123456789abcdef?pvs=4"
        self.assertEqual([(o["dossier"], o["topic"], o["name"], o["published"], o["problems"]) for o in got["record"]["outputs"]], [
            (int(b), "Globex", "adr", None, ["not a finding: https://x/1", notion]),
            (int(a), "Acme", "adr", "https://x/page", [notion])])
        self.assertEqual([(o["name"], o["problems"]) for o in got["gone"]["outputs"]], [("old", None)])
        self.assertEqual(got["unused"]["outputs"], [])

    def test_labels(self):
        p = load("pentagon.py")
        found = [(f[0], f[1]) for f in p.labels(
            'Driver: x\n\n<tr>\n<td>\n<b>Who\u2019s in</b>\n</td>\n<td>y</td>\n</tr>\n<toggle heading="h2">\nMore \u00b7 info\n</toggle>\n'
            "<b>Any risks?</b>\n- **Outcome:** z\n```\n# not one\n```\nsome **bold** words\nNote: prose\n")]
        self.assertEqual(found, [("driver", 7), ("who's in", 7), ("more \u00b7 info", 2), ("any risks?", 7), ("outcome", 7)])
        self.assertEqual(p.prompts("| Name of field | Its value here |\n| --- | --- |\n| Driver | Who drives this decision? |\n\n"
                                   "<p>\n*What came before this one?*\n</p>\n\n| Another field | Another value here |\n| --- | --- |\n"),
                         ["who drives this decision?", "what came before this one?"])
        # a label that repeats: losing the first doesn't cost the ones after it
        sections = [(s, "dossier") for s in ("Decision", "Status", "Options", "Decision")]
        found = p.labels("# Status\n# Options\n# Decision\n")
        self.assertEqual(p.misplaced(sections, found, p.align(sections, found)), ["missing: Decision"])

    def test_published(self):
        id = self.run_p("dossier", "new", "Acme").stdout.strip()
        other = self.run_p("dossier", "new", "Acme too").stdout.strip()
        for d in (id, other):
            self.run_p("prism", "follow", d, "--alias", "Acme")
        (self.tmp / "doc.md").write_text("x")
        self.run_p("output", "add", id, "doc.md")
        page = "0123456789abcdef0123456789abcdef"
        for d, via in ((id, "ambient"), (other, "ambient")):  # filed before the page was recorded as ours
            self.sql("insert into findings (dossier, source, url, excerpt, added, via) values (?, 'notion', ?, 'Acme', '2026-12-01', ?)",
                     int(d), f"https://app.notion.com/p/{page}", via)
        self.sql("insert into candidates (dossier, source, url, excerpt, added) values (?, 'notion', ?, 'x', '2026-12-01')",
                 int(id), f"https://app.notion.com/p/{page}")
        self.run_p("finding", "add", id, "--source", "slack", "--url", "https://x/1", "--excerpt", "kept")
        self.run_p("output", "published", id, "doc.md", f"https://www.notion.so/Acme-PRD-{page}?pvs=4")
        self.assertEqual(self.sql("select count(*) from candidates"), [(0,)])
        self.run_p("output", "published", id, "doc.md", f"https://app.notion.com/p/{page}")  # the same page
        self.run_p("output", "add", id, "doc.md")  # a new draft keeps its page
        url = f"https://www.notion.so/Acme-PRD-{page}"
        self.assertEqual(self.sql("select dossier, output, url from published"), [(int(id), "doc.md", url)])
        self.assertIn(f"- doc.md (markdown): {url}", self.run_p("dossier", "show", id).stdout)
        r = self.run_p("output", "published", id, "doc.md", "https://www.notion.so/" + "f" * 32, ok=False)
        self.assertIn(f"already published at {url}", r.stderr)
        self.assertIn("needs the page's URL", self.run_p("output", "published", id, "doc.md", ok=False).stderr)

        p = load("pentagon.py")
        con = sqlite3.connect(self.tmp / "home" / "pentagon.db")
        con.row_factory = sqlite3.Row
        for host in ("https://app.notion.com/p/", "https://www.notion.so/", "https://www.notion.so/Acme-PRD-"):
            hit = {"source": "notion", "title": "PRD: Acme", "url": host + page, "excerpt": "Acme"}
            self.assertFalse(p.file_finding(con, int(id), hit, "sweep"))
            self.assertFalse(p.file_candidate(con, int(id), hit))
            self.hook({"session_id": "s9", "hook_event_name": "PostToolUse", "tool_name": "mcp__n__fetch", "tool_input": {},
                       "tool_response": f"PRD: Acme {host + page}"})
        con.close()
        self.assertEqual(self.sql("select url from findings where dossier = ?", int(id)), [("https://x/1",)])
        self.assertTrue(self.sql("select 1 from findings where dossier = ?", int(other)))  # it's evidence for another dossier
        r = self.run_p("finding", "add", id, "--source", "notion", "--url", url, "--excerpt", "x", ok=False)
        self.assertIn("published from this dossier", r.stderr)

    def test_labels_arent_eaten(self):
        p = load("pentagon.py")
        self.assertEqual([f[0] for f in p.labels("# Decision: which size?\n\n## Status\n")], ["decision: which size?", "status"])
        self.assertEqual([f[0] for f in p.labels("**Status:** draft\n")], ["status"])
        self.assertEqual(p.plain("under <300 jobs\nNot in the dossier, then >5"), "under <300 jobs not in the dossier, then >5")

    def test_published_can_be_corrected(self):
        id = self.run_p("dossier", "new", "Acme").stdout.strip()
        (self.tmp / "doc.md").write_text("x")
        self.run_p("output", "add", id, "doc.md")
        self.assertIn("not a URL", self.run_p("output", "published", id, "doc.md", "acme-prd", ok=False).stderr)
        self.run_p("output", "published", id, "doc.md", "https://x/typo")
        self.run_p("output", "unpublished", id, "doc.md")
        self.run_p("finding", "add", id, "--source", "s", "--url", "https://x/typo", "--excerpt", "evidence again")
        self.run_p("output", "published", id, "doc.md", "https://x/right")
        self.assertEqual(self.sql("select url from published"), [("https://x/right",)])

    def test_outputs_from_before_structures_are_kept(self):
        self.run_p("dossier", "new", "Acme")
        body = "# Acme\r\n\n\U0001f4c1  \n"
        self.sql("drop table outputs")
        self.sql("create table outputs (dossier integer not null references dossiers(id), name text not null, format text not null,"
                 " body text not null, added text not null, primary key (dossier, name))")
        self.sql("insert into outputs values (1, 'brief', 'markdown', ?, '2026-12-01'), (1, 'r.html', 'html', '<p>', '2026-12-02')", body)
        for _ in range(2):
            self.run_p("dossier", "list")
            self.assertEqual(self.sql("select * from outputs order by name"), [
                (1, "brief", "markdown", body, "2026-12-01", None), (1, "r.html", "html", "<p>", "2026-12-02", None)])

    def test_briefs_from_before_outputs_are_kept(self):
        brief = "# Acme\r\n\n[x](https://x/1) \u2014 \U0001f4c1  \n"
        (self.tmp / "home").mkdir()
        self.sql("create table dossiers (id integer primary key, topic text not null, created text not null, brief text)")
        self.sql("insert into dossiers values (1, 'Acme', '2026-12-01', ?), (2, 'None yet', '2026-12-01', null)", brief)
        for _ in range(2):
            self.run_p("dossier", "list")
            self.assertEqual(self.sql("select dossier, name, format, body from outputs"), [(1, "brief", "markdown", brief)])
        self.run_p("output", "add", "1", str(ROOT / "README.md"), "--name", "brief")  # a newer brief isn't undone by the old one
        self.run_p("dossier", "list")
        self.assertNotEqual(self.sql("select body from outputs"), [(brief,)])

    def test_unknown_dossier_fails(self):
        r = self.run_p("finding", "add", "99", "--source", "slack", "--excerpt", "x", ok=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("no dossier 99", r.stderr)

    def test_layered_config(self):
        (self.tmp / "home").mkdir()
        (self.tmp / "home" / "config.json").write_text(json.dumps({"sources": {"zoom": None, "jira": {"doc": "j.md"}}}))
        (self.tmp / ".pentagon").mkdir()
        (self.tmp / ".pentagon" / "config.json").write_text(json.dumps({"sources": {"jira": {"via": "mcp"}}}))
        cfg = json.loads(self.run_p("config").stdout)
        self.assertNotIn("zoom", cfg["sources"])
        self.assertEqual(cfg["sources"]["jira"], {"doc": "j.md", "via": "mcp"})

    def test_install_and_doctor(self):
        (self.tmp / ".claude").mkdir()
        out = self.run_p("install").stdout
        self.assertIn("claude-code: 2 skills", out)
        self.assertIn("codex: not here, skipped", out)
        self.assertEqual((self.tmp / ".claude/skills/pentagon-canvass").resolve(), ROOT / "skills/pentagon-canvass")
        self.assertEqual((self.tmp / "home/repo").resolve(), ROOT)
        doc = self.run_p("doctor").stdout
        self.assertRegex(doc, r"claude-code +linked")
        self.assertRegex(doc, r"codex +not here")
        self.assertRegex(doc, r"slack +agent-confirm \(mcp\)")

    def hook(self, payload):
        return subprocess.run([sys.executable, str(ROOT / "pentagon.py"), "hook"], env=self.env, input=json.dumps(payload),
                              capture_output=True, text=True)

    def test_hook_logs_mcp_calls_for_the_dossier_written(self):
        id = self.run_p("dossier", "new", "Acme").stdout.strip()
        self.hook({"session_id": "s1", "tool_name": "mcp__slack__search", "tool_input": {"query": "acme"}})
        self.hook({"session_id": "s1", "tool_name": "Bash", "tool_input": {"command": f"python3 $P finding add {id} --source slack"}})
        self.hook({"session_id": "s2", "tool_name": "mcp__notion__search", "tool_input": {}})  # another session, no writes
        r = self.hook({"conversation_id": "s1", "hook_event_name": "beforeMCPExecution", "mcp_server_name": "linear",
                       "tool_name": "list_issues", "tool_input": "{}"})
        self.assertEqual(json.loads(r.stdout), {"permission": "allow"})  # Grok Build's verdict
        self.assertEqual(self.hook({"session_id": "s1", "tool_name": "Read"}).stdout, "")
        calls = json.loads(self.run_p("dossier", "show", id, "--json").stdout)["calls"]
        self.assertEqual([c["tool"] for c in calls], ["mcp__slack__search", "mcp__linear__list_issues"])
        self.assertEqual(self.hook("not a dict").returncode, 0)

    def test_install_hooks_keeps_other_hooks(self):
        (self.tmp / ".claude").mkdir()
        other = {"matcher": "Edit", "hooks": [{"type": "command", "command": "other.sh"}]}
        (self.tmp / ".claude/settings.json").write_text(json.dumps({"model": "x", "hooks": {"PreToolUse": [other]}}))
        self.run_p("install")
        self.run_p("install")  # twice: replaces its own group, doesn't add a second
        s = json.loads((self.tmp / ".claude/settings.json").read_text())
        self.assertEqual(s["model"], "x")
        pre = s["hooks"]["PreToolUse"]
        self.assertEqual(len(pre), 2)
        self.assertEqual(pre[0], other)
        self.assertTrue(pre[1]["hooks"][0]["command"].endswith("pentagon.py hook"))
        self.assertEqual(s["hooks"]["PostToolUse"][0]["matcher"], "mcp__.*")
        self.assertRegex(self.run_p("doctor").stdout, r"claude-code +linked · hooks installed")

    def test_follow_match_and_migration(self):
        (self.tmp / "home").mkdir()
        con = sqlite3.connect(self.tmp / "home" / "pentagon.db")  # a database from before prism
        con.executescript("create table dossiers (id integer primary key, topic text not null, created text not null, brief text);"
                          "create table findings (id integer primary key, dossier integer not null, source text not null, title text,"
                          " url text, excerpt text not null, at text, added text not null);"
                          "insert into dossiers values (1, 'Acme', '2026-12-01', null);"
                          "insert into findings values (1, 1, 'slack', null, 'https://x/0', 'old', null, '2026-12-01');")
        con.close()
        self.run_p("prism", "follow", "1", "--alias", "Acme", "--alias", "ACME Corp", "--every", "30")
        self.run_p("prism", "follow", "1", "--alias", "Acme")  # again: updates, doesn't duplicate
        self.assertEqual(self.sql("select excerpt, via from findings"), [("old", None)])
        self.assertRegex(self.run_p("prism", "list").stdout, r"1  every +60 min  swept never +Acme: Acme")
        self.run_p("prism", "unfollow", "1")
        self.assertEqual(self.run_p("prism", "list").stdout, "")
        self.assertIn("needs a dossier id", self.run_p("prism", "follow", ok=False).stderr)
        p = load("pentagon.py")
        m = p.matcher(["Acme", "Acme Corp"])
        self.assertEqual(m.search("re: ACME CORP rollout").group(), "ACME CORP")
        self.assertEqual([x.group() for x in m.finditer("Acme's plan, two Acmes")], ["Acme's", "Acmes"])
        self.assertIsNone(m.search("acmeville"))
        self.assertIsNone(m.search("subacme"))
        text = "x" * 400 + " the acme rollout " + "y" * 400
        self.assertEqual(p.window(text, m.search(text), 5), "the acme roll")
        self.assertEqual(len(p.window(text, m.search(text), 160)), 160 + len("acme") + 160)

    def test_hook_files_ambient_findings(self):
        a = self.run_p("dossier", "new", "Acme").stdout.strip()
        b = self.run_p("dossier", "new", "Globex").stdout.strip()
        self.run_p("prism", "follow", a, "--alias", "Acme")
        self.run_p("prism", "follow", b, "--alias", "Globex")
        body = json.dumps({"messages": [{"text": "Acme rollout paused", "permalink": "https://acme.slack.com/archives/C1/p1"},
                                        {"text": "unrelated", "permalink": "https://acme.slack.com/archives/C1/p2"}]})
        post = {"session_id": "s1", "hook_event_name": "PostToolUse", "tool_name": "mcp__03cd__slack_search",
                "tool_input": {}, "tool_response": [{"type": "text", "text": body}]}
        self.assertEqual(self.hook(post).returncode, 0)
        self.hook(post)  # the same result twice: one finding
        self.assertEqual(self.sql("select dossier, source, url, via from findings"),
                         [(int(a), "slack", "https://acme.slack.com/archives/C1/p1", "ambient")])
        self.assertEqual(self.sql("select count(*) from calls"), [(0,)])  # results aren't calls
        # a session canvassing Globex records its own findings, so its results aren't filed there
        self.hook({"session_id": "s2", "tool_name": "Bash", "tool_input": {"command": f"pentagon.py finding add {b} --source x"}})
        self.hook({**post, "session_id": "s2", "tool_response": "Globex signed, see https://notion.so/p"})
        self.assertEqual(self.sql("select count(*) from findings where dossier = ?", int(b)), [(0,)])
        r = self.hook({"conversation_id": "s3", "hook_event_name": "afterMCPExecution", "mcp_server_name": "notion",
                       "tool_name": "search", "tool_input": "{}", "result_json": "Globex signed, uncited"})
        self.assertEqual(r.stdout, "")
        self.assertEqual(self.sql("select source, url, excerpt from findings where dossier = ?", int(b)),
                         [("notion", None, "Globex signed, uncited")])
        self.assertEqual(self.hook({**post, "tool_response": {"deep": [1, None, "{not json"]}}).returncode, 0)
        # a canvass recording the same link takes over the ambient finding rather than repeating it
        self.run_p("finding", "add", a, "--source", "slack", "--url", "https://acme.slack.com/archives/C1/p1", "--excerpt", "paused, per Dana")
        self.assertEqual(self.sql("select excerpt, via from findings where dossier = ?", int(a)), [("paused, per Dana", None)])

    def sweep_config(self, **budget):
        (self.tmp / "fake.py").write_text(FAKE_SOURCE)
        self.env.update(FAKE_TOKEN="t0ken", FAKE_LOG=str(self.tmp / "log"))
        self.project_config({"sources": {"slack": {"sweep": None}, "notion": {"sweep": None}, "linear": {"sweep": None},
                                         "fake": {"doc": "x.md", "sweep": {"module": str(self.tmp / "fake.py"), "token": "FAKE_TOKEN"}}},
                             "prism": {"budget": budget}})

    def test_sweep(self):
        self.sweep_config()
        a = self.run_p("dossier", "new", "Acme").stdout.strip()
        self.run_p("prism", "follow", a, "--alias", "acme")
        self.run_p("prism", "sweep", "--estimate")
        self.assertEqual(self.sql("select count(*) from findings union all select count(*) from candidates union all "
                                  "select count(*) from cursors"), [(0,), (0,), (0,)])
        out = self.run_p("prism", "sweep").stdout
        self.assertIn("fake: 3 hits, 1 new findings, 1 unsorted", out)
        self.assertEqual(self.sql("select url, via from findings"), [("https://x/1", "sweep")])
        self.assertEqual(self.sql("select url from candidates"), [("https://x/2",)])
        cursor = self.sql("select at from cursors")[0][0]
        terms, since, limit = json.loads((self.tmp / "log").read_text().splitlines()[-1])
        self.assertEqual((terms, limit), (["acme"], 100))  # no source pages past 100
        self.assertLess(since, cursor)  # first sweep looks back lookback_days
        self.assertNotIn("fake", self.run_p("prism", "sweep").stdout)  # not due again for an hour
        self.sql("update watches set last_swept = null")
        self.sql("insert into candidates (dossier, source, url, excerpt, added) values (?, 'fake', 'https://x/old', 'x', '2020-01-01')", int(a))
        self.env["FAKE_FAIL"] = "1"
        self.assertIn("fake: failed, down", self.run_p("prism", "sweep").stderr)
        self.assertEqual(self.sql("select at from cursors")[0][0], cursor)  # kept for the next sweep
        self.assertEqual(self.sql("select url from candidates"), [("https://x/2",)])  # expired one purged

    def test_sweep_budget(self):
        self.sweep_config(items_per_sweep=3)
        a = self.run_p("dossier", "new", "Acme").stdout.strip()
        b = self.run_p("dossier", "new", "Beta").stdout.strip()
        self.run_p("prism", "follow", a, "--alias", "acme")
        self.run_p("prism", "follow", b, "--alias", "beta")
        self.assertIn("stopped at the 3-item budget", self.run_p("prism", "sweep").stdout)
        self.assertEqual(self.sql("select dossier from cursors"), [(int(a),)])
        self.assertEqual(self.sql("select dossier from watches where last_swept is null"), [(int(b),)])
        self.assertIn("Beta", self.run_p("prism", "sweep").stdout)  # picks up where it stopped

    def test_sweep_resumes_a_cut_off_source(self):
        self.sweep_config(items_per_sweep=2)
        at = [(datetime.now(timezone.utc) - timedelta(days=3 - n)).isoformat(timespec="seconds") for n in range(3)]  # within lookback_days
        (self.tmp / "fake.py").write_text(
            "def search(terms, since, limit, token):\n"
            f"    hits = [{{'title': f'acme {{n}}', 'url': f'https://x/{{n}}', 'excerpt': 'acme', 'at': {at}[n]}}"
            " for n in (2, 1, 0)]\n"
            "    return sorted([h for h in hits if h['at'] >= since], key=lambda h: h['at'])[:limit]\n")
        a = self.run_p("dossier", "new", "Acme").stdout.strip()
        self.run_p("prism", "follow", a, "--alias", "acme")
        self.run_p("prism", "sweep")
        self.sql("update watches set last_swept = null")
        self.run_p("prism", "sweep")
        self.assertEqual(self.sql("select url from findings order by url"), [("https://x/0",), ("https://x/1",), ("https://x/2",)])

    def test_tracking_params_dont_duplicate_findings(self):
        a = self.run_p("dossier", "new", "Acme").stdout.strip()
        self.run_p("prism", "follow", a, "--alias", "Acme")
        self.hook({"session_id": "s1", "hook_event_name": "PostToolUse", "tool_name": "mcp__n__fetch", "tool_input": {},
                   "tool_response": "Acme page https://app.notion.com/p/abc?pvs=204 and later Acme https://app.notion.com/p/abc"})
        self.run_p("finding", "add", a, "--source", "slack", "--url", "https://a.slack.com/archives/C1/p1?thread_ts=1&utm_source=x",
                   "--excerpt", "reply")
        self.run_p("finding", "add", a, "--source", "slack", "--url", "https://a.slack.com/archives/C1/p1", "--excerpt", "parent")
        self.assertEqual(self.sql("select url from findings order by id"), [
            ("https://app.notion.com/p/abc",), ("https://a.slack.com/archives/C1/p1?thread_ts=1",), ("https://a.slack.com/archives/C1/p1",)])

    def test_classify(self):
        self.sweep_config(classify_items_per_day=2)
        a = self.run_p("dossier", "new", "Acme").stdout.strip()
        self.run_p("prism", "follow", a, "--alias", "acme")
        for n in range(3):
            self.sql("insert into candidates (dossier, source, url, excerpt, added) values (?, 'fake', ?, 'x', datetime('now'))",
                     int(a), f"https://x/c{n}")
        self.assertIn("no classifier set", self.run_p("prism", "classify").stdout)
        reply = "Sure, here you go:\n```json\n[1]\n```"
        self.project_config({"prism": {"classifier": "echo", "budget": {"classify_items_per_day": 2}},
                             "classifiers": {"echo": {"module": "classifiers/command.py", "batch": 1,
                                                      "command": [sys.executable, "-c", f"import sys; sys.stdin.read(); print({reply!r})"]}}})
        self.assertIn("would classify 2", self.run_p("prism", "classify", "--estimate").stdout)
        self.run_p("prism", "classify")
        self.assertEqual(self.sql("select url, via from findings"), [("https://x/c0", "classify"), ("https://x/c1", "classify")])
        self.assertEqual(self.sql("select count(*) from candidates where classified is null"), [(1,)])  # over today's budget
        self.assertRegex(self.run_p("doctor").stdout, r"echo +ready · in use")
        c = load("classifiers/command.py")
        self.assertIn("1. Topic: Acme (also called acme)\n   fake: t excerpt",
                      c.prompt([{"topic": "Acme", "aliases": ["acme"], "source": "fake", "title": "t", "excerpt": "excerpt"}]))
        self.assertEqual(c.parse("[3] then [1, 2]"), {1, 2})
        with self.assertRaises(ValueError):
            c.parse("I can't tell")

    def test_sweep_modules_parse_their_apis(self):
        linear = load("sources/linear.py").parse({"data": {
            "issues": {"nodes": [{"identifier": "ENG-1", "title": "Acme", "url": "https://linear.app/x/issue/ENG-1",
                                  "updatedAt": "2026-12-10T00:00:00.000Z", "description": None}]},
            "comments": {"nodes": [{"body": "acme slipped", "url": "https://linear.app/x/issue/ENG-1#comment-1",
                                    "updatedAt": "2026-12-11T00:00:00.000Z", "issue": {"identifier": "ENG-1", "title": "Acme"}}]}}})
        self.assertEqual([(i["title"], i["excerpt"]) for i in linear], [("ENG-1 Acme", "Acme"), ("ENG-1 Acme (comment)", "acme slipped")])
        with self.assertRaises(RuntimeError):
            load("sources/linear.py").parse({"errors": [{"message": "auth"}]})
        slack = load("sources/slack.py").parse({"ok": True, "messages": {"matches": [
            {"ts": "1765411200.000100", "text": "acme paused", "permalink": "https://a.slack.com/archives/C1/p1",
             "channel": {"name": "eng"}, "username": "dana"}]}})
        self.assertEqual(slack, [{"title": "#eng · dana", "url": "https://a.slack.com/archives/C1/p1", "excerpt": "acme paused",
                                  "at": "2025-12-11T00:00:00+00:00"}])
        with self.assertRaises(RuntimeError):
            load("sources/slack.py").parse({"ok": False, "error": "missing_scope"})
        notion = load("sources/notion.py").parse({"results": [
            {"url": "https://notion.so/a", "last_edited_time": "2026-12-11T10:00:00.000Z",
             "properties": {"Name": {"type": "title", "title": [{"plain_text": "Acme plan"}]}}},
            {"url": "https://notion.so/b", "last_edited_time": "2026-11-01T10:00:00.000Z", "properties": {}}]}, "2026-12-01")
        self.assertEqual([(n["title"], n["url"]) for n in notion], [("Acme plan", "https://notion.so/a")])

    def test_git_hooks_rebuild_the_app_when_main_changes_it(self):
        repo = self.tmp / "repo"
        repo.mkdir()
        g = lambda *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=repo, env=self.env,
                                      check=True, capture_output=True)
        (repo / "pentagon.py").write_text(  # stands in for the real build: marks it ran, records the commit like app_build
            "import os, pathlib, subprocess, sys; pathlib.Path(sys.argv[0]).with_name('built').write_text(' '.join(sys.argv[1:]));"
            "pathlib.Path(os.environ['PENTAGON_HOME'], 'app-commit').write_text(subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True))")
        (repo / "app").mkdir()
        (repo / "app/ui.html").write_text("v1")
        g("init", "-q", "-b", "main")
        g("add", "-A")
        g("commit", "-qm", "one")
        (self.tmp / "home").mkdir()
        (self.tmp / "home/app-commit").write_text(subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True))
        (repo / ".git/hooks/post-rewrite").write_text("#!/bin/sh\necho mine\n")
        p = load("pentagon.py")
        p.install_git_hooks(repo)
        self.assertEqual((repo / ".git/hooks/post-rewrite").read_text(), "#!/bin/sh\necho mine\n")  # not ours: left alone
        self.assertFalse(p.git_hooks_installed(repo))
        built = repo / "built"
        def merged(branch, path, text):
            g("checkout", "-qb", branch)
            (repo / path).write_text(text)
            g("add", "-A")
            g("commit", "-qm", branch)
            g("checkout", "-q", "main")
            built.unlink(missing_ok=True)
            g("merge", "-q", branch)
            for _ in range(50):  # the hook builds in the background
                if built.exists():
                    return built.read_text()
                subprocess.run(["sleep", "0.1"])
        self.assertIsNone(merged("docs", "README.md", "x"))  # app/ untouched
        self.assertEqual(merged("ui", "app/ui.html", "v2"), "app build")
        built.unlink()
        g("checkout", "-q", "docs")  # not the default branch
        g("checkout", "-q", "-b", "other", "ui")
        g("checkout", "-q", "main")  # back on main, already built from it
        subprocess.run(["sleep", "0.5"])
        self.assertFalse(built.exists())

    def test_sources_follow_contract(self):
        sources = json.loads((ROOT / "defaults.json").read_text())["sources"]
        docs = {p.name for p in (ROOT / "sources").glob("*.md")} - {"CONTRACT.md"}
        self.assertEqual({Path(s["doc"]).name for s in sources.values()}, docs, "every doc registered, every entry has a doc")
        for name, s in sources.items():
            text = (ROOT / s["doc"]).read_text()
            self.assertEqual(re.findall(r"^## (\w+)", text, re.M), SECTIONS, name)


if __name__ == "__main__":
    unittest.main()
