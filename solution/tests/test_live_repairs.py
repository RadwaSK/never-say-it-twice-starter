"""Regressions from the first live run: a persisted `cd`, and a hand-edited protected block."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "projectdna.py"
BLOCK = "<work-log>\n- Files use the prefix violet.\n</work-log>\n"
NOTES = "# Notes\n- Files use the prefix violet.\n\n" + BLOCK


class Repairs(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        (self.root / ".git").mkdir()
        (self.root / "svc").mkdir()
        (self.root / "svc" / "Makefile").write_text("check-svc:\n\t@echo ok\n")
        (self.root / "CLAUDE.md").write_text(NOTES)

    def hook(self, name, tool, given, cwd=None, **extra):
        event = dict(hook_event_name=name, session_id="s1", tool_name=tool, tool_input=given,
                     cwd=str(cwd or self.root), **extra)
        done = subprocess.run([sys.executable, "-B", str(SCRIPT), "hook"], input=json.dumps(event),
                              capture_output=True, text=True, timeout=30,
                              env=dict(os.environ, CLAUDE_PROJECT_DIR=str(self.root)))
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def test_fix_is_learned_when_the_success_reports_the_new_cwd(self):
        self.hook("PostToolUseFailure", "Bash", {"command": "make check-svc"}, tool_use_id="a",
                  error="Exit code 2\nmake: *** No rule to make target `check-svc'.  Stop.")
        self.hook("PostToolUse", "Bash", {"command": "cd svc && make check-svc"},
                  cwd=self.root / "svc", tool_use_id="b",
                  tool_response={"stdout": "ok", "stderr": "", "interrupted": False})
        rules = json.loads((self.root / ".projectdna" / "memory.json").read_text())["rules"]
        self.assertEqual([(r["status"], r["recovery"]["good"]["dir"]) for r in rules],
                         [("agreed", "svc")])

    def denied(self, tool, **given):
        given["file_path"] = str(self.root / "CLAUDE.md")
        return '"deny"' in self.hook("PreToolUse", tool, given, tool_use_id="c")

    def test_edits_that_change_the_work_log_section_are_denied(self):
        inside = {"old_string": "violet.\n</work-log>", "new_string": "copper.\n</work-log>"}
        self.assertTrue(self.denied("Edit", **inside))
        self.assertTrue(self.denied("MultiEdit", edits=[inside]))
        self.assertTrue(self.denied("Edit", old_string="violet", new_string="copper",
                                    replace_all=True))
        self.assertTrue(self.denied("Write", content="# Notes\n"))
        self.assertEqual((self.root / "CLAUDE.md").read_text(), NOTES)

    def test_edits_outside_the_section_pass(self):
        self.assertFalse(self.denied("Edit", old_string="violet", new_string="copper"))
        self.assertFalse(self.denied("Write", content="# New notes\n" + BLOCK))
        other = {"file_path": str(self.root / "notes.md"), "content": "x"}
        self.assertNotIn('"deny"', self.hook("PreToolUse", "Write", other, tool_use_id="d"))


if __name__ == "__main__":
    unittest.main()
