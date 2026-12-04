"""A sensitive value must not be stored just because the writer's field drops its label."""
import json
import unittest

from test_capture import SESSION, TOOL, Base


class LaunderedValueTest(Base):
    def transcript(self, *entries):
        path = self.tmp / "transcript.jsonl"
        path.write_text("".join(json.dumps(e) + "\n" for e in entries))
        return str(path)

    def decide(self, path, claim):
        return self.hook(hook_event_name="PreToolUse", tool_name=TOOL, session_id=SESSION,
                         transcript_path=path,
                         tool_input={"key": "dock.door", "claim": claim, "status": "agreed"})

    def test_value_labelled_by_the_user_or_a_tool_is_refused_without_echo(self):
        typed = {"type": "user", "message": {"content": "The dock door code is walnut now."}}
        printed = {"type": "user", "message": {"content": [
            {"type": "tool_result", "content": "SERVICE_LOGIN=bluebird\nready"}]}}
        path = self.transcript(typed, printed)
        for value in ("walnut", "bluebird"):
            out = self.decide(path, "Open the loading dock with %s." % value)
            self.assertEqual(out["permissionDecision"], "deny", value)
            self.assertNotIn(value, json.dumps(out))

    def test_ordinary_agreements_and_plugin_text_pass(self):
        path = self.transcript(
            {"type": "user", "message": {"content": "The token is stored in the vault. "
                                                    "Labels use UTC."}},
            {"type": "assistant", "message": {"content": "The password is labels."}})
        self.assertEqual(self.decide(path, "Labels use UTC.")["permissionDecision"], "allow")
        self.assertEqual(self.decide(str(self.tmp / "none"), "Labels use UTC.")
                         ["permissionDecision"], "allow")


if __name__ == "__main__":
    unittest.main()
