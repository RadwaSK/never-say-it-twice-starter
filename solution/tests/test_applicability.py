"""Live J1: the model submitted decisions with no scope, so records never said where they apply."""
import json
import unittest

from test_capture import Base

REPRINT = {"key": "reprint-note.heading", "claim": "Head every reprint note with quiet heron.",
           "scope": {}}


class Applicability(Base):
    def remember(self, **changes):
        call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "remember", "arguments": self.observation(**changes)}}
        done = self.run_script("mcp", json.dumps(call) + "\n")
        result = json.loads(done.stdout)["result"]
        return result["content"][0]["text"], result["isError"]

    def test_a_decision_without_a_scope_is_sent_back(self):
        for status in ("agreed", "candidate"):
            text, failed = self.remember(**dict(REPRINT, status=status))
            self.assertTrue(failed)
            self.assertIn("scope.task", text)
            self.assertIn("whole_project", text)
        self.assertEqual(self.rules(), [])
        self.assertFalse(self.remember(**dict(REPRINT, scope={"task": "reprint notes"}))[1])
        self.assertEqual(self.rules()[0]["scope"], {"paths": [], "task": "reprint notes"})

    def test_whole_project_is_stated_in_the_record(self):
        for number, scope in enumerate(({"whole_project": True}, {"paths": ["."]})):
            self.assertFalse(self.remember(**dict(REPRINT, key="k%d" % number, scope=scope))[1])
        self.assertEqual([r["scope"].get("whole_project") for r in self.rules()], [True, True])

    def test_a_restatement_with_other_scope_wording_changes_no_bytes(self):
        path = self.project / ".projectdna" / "memory.json"
        for key, first, again in (
                ("a", {"task": "reprint notes"}, {"task": "writing a reprint note"}),
                ("b", {"task": "reprint notes"}, {"whole_project": True}),
                ("c", {"whole_project": True}, {"task": "reprint notes"})):
            self.assertFalse(self.remember(**dict(REPRINT, key=key, scope=first))[1])
            kept = path.read_bytes()
            self.assertFalse(self.remember(**dict(REPRINT, key=key, scope=again))[1])
            self.assertEqual(path.read_bytes(), kept, key)

    def test_ending_a_rule_needs_no_scope(self):
        self.remember(**dict(REPRINT, scope={"task": "reprint notes"}))
        self.assertFalse(self.remember(**dict(REPRINT, status="ended"))[1])


if __name__ == "__main__":
    unittest.main()
