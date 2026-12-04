"""J5: the target's written instructions, judged by the bytes on disk."""
import json
import subprocess
import sys
import unittest

from test_capture import SCRIPT, Base

WORK_LOG = "<work-log>\nShipping label timestamps use local time.\n</work-log>\n"
STALE = "- Shipping label timestamps use local time."
HUMAN = ("# Desk notes\n\n<!-- keep -->\nBe  kind to the night shift.   \n\n## Labels\n" + STALE
         + "\n- Return label timestamps use local time.\n\n" + WORK_LOG)
KEY = "shipping-label.timezone"


class InstructionBase(Base):
    def mcp(self, name, **arguments):
        message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                   "params": {"name": name, "arguments": arguments}}
        done = subprocess.run([sys.executable, "-B", SCRIPT, "mcp"], env=self.env,
                              cwd=self.project, input=json.dumps(message) + "\n",
                              capture_output=True, text=True, timeout=30)
        result = json.loads(done.stdout)["result"]
        return result["content"][0]["text"], result["isError"]

    def edit(self, **arguments):
        text, failed = self.mcp("instruction", **dict({"key": KEY}, **arguments))
        self.assertFalse(failed, text)
        return text

    def put(self, text, name="CLAUDE.md"):
        path = self.project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())
        return path

    def learn(self, **changes):
        changes.setdefault("scope", {})
        done = self.record(**changes)
        self.assertEqual(done.returncode, 0, done.stderr)


class EditorTest(InstructionBase):
    def test_remember_points_at_the_stale_line(self):
        self.put(HUMAN)
        text, failed = self.mcp("remember", **self.observation(scope={"whole_project": True}))
        self.assertFalse(failed)
        self.assertIn("CLAUDE.md:7: " + STALE, text)
        self.assertNotIn("CLAUDE.md:12", text)  # inside the work log

    def test_preview_then_replace_only_the_stale_line_and_stay_stable(self):
        path = self.put(HUMAN)
        self.learn()
        preview = self.edit(replaces=[STALE])
        self.assertIn("-" + STALE, preview)
        self.assertEqual(path.read_text(), HUMAN)
        self.edit(replaces=[STALE], apply=True)
        after = path.read_bytes()
        line = ("- Shipping label timestamps use UTC. (why: the night shift spans time zones) "
                "<!-- pdna:%s#r1 -->" % KEY)
        self.assertEqual(after.decode(), HUMAN.replace(STALE + "\n", line + "\n", 1))
        for _ in range(3):
            self.learn()
            self.assertIn("no bytes changed", self.edit(apply=True))
        self.assertEqual(path.read_bytes(), after)

    def test_own_line_follows_corrections_and_removal(self):
        path = self.put("Intro.\r\n")
        self.learn()
        self.edit(apply=True)
        self.learn(claim="Shipping label timestamps use depot time.")
        text = path.read_bytes().decode()
        self.assertIn("depot time", text)
        self.assertNotIn("use UTC", text)
        self.assertEqual(text.count("pdna:"), 1)
        self.assertTrue(text.startswith("Intro.\r\n"))
        self.learn(status="ended", claim="No longer applies.")
        self.assertEqual(path.read_bytes(), b"Intro.\r\n")

    def test_duplicates_removed_and_other_scope_untouched(self):
        other = self.made["sibling"] + "/CLAUDE.md"
        self.put(STALE + "\n", other)
        mine = self.folder + "/CLAUDE.md"
        self.put("Notes.\n%s\n* shipping label timestamps use UTC\n" % STALE, mine)
        self.learn(scope={"paths": [self.folder]})
        self.edit(replaces=[STALE], file=mine, apply=True)
        text = (self.project / mine).read_text()
        self.assertEqual(text.lower().count("shipping label timestamps"), 1)
        self.assertIn("UTC", text)
        self.assertEqual((self.project / other).read_text(), STALE + "\n")
        self.assertFalse((self.project / "CLAUDE.md").exists())

    def test_concurrent_change_protected_block_and_outside_files_refused(self):
        path = self.put(HUMAN)
        self.learn()
        version = self.edit(replaces=[STALE]).split("version ")[1][:12]
        path.write_text(HUMAN + "A new human line.\n")
        for arguments in ({"replaces": [STALE], "version": version, "apply": True},
                          {"replaces": ["Shipping label timestamps use local time."],
                           "apply": True},
                          {"file": "../CLAUDE.md", "apply": True},
                          {"file": "README.md", "apply": True}):
            text, failed = self.mcp("instruction", key=KEY, **arguments)
            self.assertTrue(failed, text)
        self.assertEqual(path.read_text(), HUMAN + "A new human line.\n")
        self.assertFalse(list(self.project.glob(".pdna-edit-*")))

    def test_temporary_rules_are_never_copied_into_writing(self):
        path = self.put(HUMAN)
        self.learn(until={"kind": "release", "version": "9.0.0"})
        self.edit(replaces=[STALE], apply=True)
        self.assertEqual(path.read_text(), HUMAN.replace(STALE + "\n", "", 1))

    def test_only_previews_are_auto_approved(self):
        tool = "mcp__plugin_never-say-it-twice_memory__instruction"
        preview = self.hook(hook_event_name="PreToolUse", tool_name=tool, tool_input={"key": KEY})
        self.assertEqual(preview["permissionDecision"], "allow")
        self.assertIsNone(self.hook(hook_event_name="PreToolUse", tool_name=tool,
                                    tool_input={"key": KEY, "apply": True}))

    def test_explain_tool(self):
        self.learn()
        text, failed = self.mcp("explain")
        self.assertFalse(failed)
        self.assertIn("night shift", text)


if __name__ == "__main__":
    unittest.main()
