import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SECTIONS = ["Handles", "Requires", "Search", "Record", "Gaps"]


class Pentagon(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.env = {**os.environ, "PENTAGON_HOME": str(self.tmp / "home"), "HOME": str(self.tmp)}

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
        self.assertIn("claude-code: 1 skills", out)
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
        self.assertRegex(self.run_p("doctor").stdout, r"claude-code +linked · hooks installed")

    def test_sources_follow_contract(self):
        sources = json.loads((ROOT / "defaults.json").read_text())["sources"]
        docs = {p.name for p in (ROOT / "sources").glob("*.md")} - {"CONTRACT.md"}
        self.assertEqual({Path(s["doc"]).name for s in sources.values()}, docs, "every doc registered, every entry has a doc")
        for name, s in sources.items():
            text = (ROOT / s["doc"]).read_text()
            self.assertEqual(re.findall(r"^## (\w+)", text, re.M), SECTIONS, name)


if __name__ == "__main__":
    unittest.main()
