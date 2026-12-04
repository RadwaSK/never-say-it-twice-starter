"""J4: learn from a real failure. Commands run for real; hooks get what Claude Code would send.

Payload shapes follow what CLI 2.1.334 sends: a nonzero Bash exit arrives as
PostToolUseFailure with error "Exit code N\\n<output>", success as PostToolUse.
"""
import json
import shutil
import subprocess
import sys
import unittest

from test_capture import PLUGIN, Base

sys.path.insert(0, str(PLUGIN / "scripts"))
import recovery  # noqa: E402

FIRST, SECOND, THIRD = ("session-one", "session-two", "session-three")


@unittest.skipUnless(shutil.which("make"), "make is not installed")
class RecoveryBase(Base):
    def setUp(self):
        super().setUp()
        self.good = "make " + self.made["check_target"]
        self.counter = 0

    def event(self, name, command, session, ident, cwd=None, **extra):
        return self.hook(hook_event_name=name, tool_name="Bash", tool_use_id=ident,
                         tool_input={"command": command}, session_id=session,
                         cwd=str(cwd or self.project), **extra)

    def bash(self, command, session=FIRST, cwd=None):
        """Ask the hooks, run the command unless denied, report the result back."""
        self.counter += 1
        ident = "toolu_%d" % self.counter
        before = self.event("PreToolUse", command, session, ident, cwd) or {}
        if before.get("permissionDecision") == "deny":
            return "denied", before["permissionDecisionReason"]
        done = subprocess.run(command, shell=True, cwd=str(cwd or self.project), env=self.env,
                              capture_output=True, text=True, timeout=60)
        if done.returncode:
            self.event("PostToolUseFailure", command, session, ident, cwd, is_interrupt=False,
                       error="Exit code %d\n%s%s" % (done.returncode, done.stdout, done.stderr))
            return "failed", done.stderr
        self.event("PostToolUse", command, session, ident, cwd, tool_response={
            "stdout": done.stdout, "stderr": done.stderr, "interrupted": False})
        return "passed", done.stdout

    def fixes(self, status="agreed"):
        return [r for r in self.rules() if "recovery" in r and r["status"] == status]

    def prompt(self, text, session=SECOND):
        out = self.hook(hook_event_name="UserPromptSubmit", prompt=text, session_id=session,
                        cwd=str(self.project))
        return (out or {}).get("additionalContext", "")

    def learn(self):
        self.assertEqual(self.bash("make test")[0], "failed")
        self.assertEqual(self.bash(self.good)[0], "passed")
        (rule,) = self.fixes()
        return rule


class LearnTest(RecoveryBase):
    def test_obsolete_target_then_replacement_used_first_in_a_new_session(self):
        rule = self.learn()
        self.assertEqual((rule["recovery"]["bad"]["cmd"], rule["recovery"]["good"]["cmd"]),
                         ("make test", self.good))
        self.assertIn("no rule for that target", rule["rationale"])
        self.assertEqual(rule["origin"]["session_id"], FIRST)
        context = self.prompt("Please run the tests.")
        self.assertIn(self.good, context)
        self.assertIn("make test", context)
        self.assertEqual(self.prompt("What colour is the harbour door?", THIRD), "")
        # A fresh session that tries the old command anyway is stopped before it runs.
        outcome, reason = self.bash("make test", THIRD)
        self.assertEqual(outcome, "denied")
        self.assertIn(self.good, reason)
        self.assertEqual(self.bash(self.good, THIRD)[0], "passed")
        # Only once: an insisting second attempt is the user's to decide.
        self.assertEqual(self.bash("make test", THIRD)[0], "failed")

    def test_wrong_folder_then_corrected_folder(self):
        package = self.project / "pkg"
        package.mkdir()
        (package / "Makefile").write_text("vet:\n\t@echo ok\n")
        self.assertEqual(self.bash("make vet")[0], "failed")
        self.assertEqual(self.bash("cd pkg && make vet")[0], "passed")
        (rule,) = self.fixes()
        self.assertEqual((rule["scope"]["paths"], rule["recovery"]["bad"]["dir"]), (["pkg"], ""))
        self.assertEqual(self.bash("make vet", SECOND)[0], "denied")
        # The same command in the right place is untouched.
        self.assertEqual(self.bash("make vet", THIRD, cwd=package)[0], "passed")

    def test_renamed_test_entry_point(self):
        (self.project / "run_tests.py").write_text("print('ok')\n")
        self.assertEqual(self.bash("python3 test_all.py")[0], "failed")
        self.assertEqual(self.bash("python3 run_tests.py")[0], "passed")
        self.assertEqual(self.fixes()[0]["recovery"]["class"], "missing-file")

    def test_masked_pipeline_failure_counts_but_masked_success_does_not(self):
        self.assertEqual(self.bash("make test 2>&1 | tail -5")[0], "passed")
        self.bash(self.good + " 2>&1 | tail -5")
        self.assertEqual(self.fixes(), [])
        self.bash(self.good)
        self.assertEqual(len(self.fixes()), 1)

    def test_user_correction_links_an_otherwise_unrelated_command(self):
        (self.project / "Makefile").write_text("ship:\n\t@exit 1\nferry:\n\t@echo ok\n")
        self.assertEqual(self.bash("make ship")[0], "failed")
        self.prompt("No, here we use `make ferry` for that.", FIRST)
        self.assertEqual(self.bash("make ferry")[0], "passed")
        self.assertIn("user named it", self.fixes()[0]["rationale"])
        # An ordinary error is never certain to repeat, so nothing is blocked.
        self.assertEqual(self.bash("make ship", SECOND)[0], "failed")


class NoFalseFixTest(RecoveryBase):
    def test_isolated_failure_and_unrelated_success(self):
        self.bash("make test")
        self.bash("make manifest")
        self.bash("ls")
        self.assertEqual(self.rules(), [])
        self.assertEqual(self.bash("make test", SECOND)[0], "failed")  # nothing blocks

    def test_transient_cancelled_and_code_failures(self):
        for ident, extra in (("a", {"error": "Exit code 1\ncurl: connection timed out"}),
                             ("b", {"error": "Exit code 130\n", "is_interrupt": True}),
                             ("c", {"error": "Exit code 2\nmake: *** [%s] Error 1"
                                             % self.made["check_target"]})):
            self.event("PostToolUseFailure", "make test", FIRST, ident, **extra)
        self.bash(self.good)
        self.assertEqual(self.rules(), [])

    def test_unsupported_command_is_context_only(self):
        self.event("PostToolUseFailure", "just test", FIRST, "a",
                   error="Exit code 127\nzsh: command not found: just")
        self.bash(self.good)
        self.assertEqual(self.fixes()[0]["recovery"]["class"], "unavailable")
        before = self.event("PreToolUse", "just test", SECOND, "b")
        self.assertNotIn("permissionDecision", before)
        self.assertIn(self.good, before["additionalContext"])

    def test_other_session_and_reordered_events_do_not_link(self):
        self.bash(self.good)
        self.bash("make test", FIRST)
        self.bash(self.good, SECOND)
        self.assertEqual(self.rules(), [])

    def test_similar_name_without_a_known_purpose_stays_a_candidate(self):
        (self.project / "Makefile").write_text("ferry-north:\n\t@echo ok\n")
        self.bash("make ferry-nort")
        self.bash("make ferry-north")
        self.assertEqual(self.fixes(), [])
        self.assertEqual(len(self.fixes("candidate")), 1)
        self.assertEqual(self.prompt("Run make ferry-nort"), "")
        self.assertEqual(self.bash("make ferry-nort", SECOND)[0], "failed")


class ClassifyTest(unittest.TestCase):
    def test_missing_script_is_not_read_as_an_unsupported_machine(self):
        entry = {"family": "script", "cmd": "sh scripts/run_tests.sh"}
        missing = "Exit code 127\nsh: scripts/run_tests.sh: No such file or directory"
        self.assertEqual(recovery.classify(entry, missing), "missing-file")
        inside = "Exit code 127\nscripts/run_tests.sh: line 2: jq: command not found"
        self.assertEqual(recovery.classify(entry, inside), "unavailable")


class EvidenceChangesTest(RecoveryBase):
    def test_duplicate_callbacks_change_nothing(self):
        self.learn()
        store = self.project / ".projectdna" / "memory.json"
        saved = store.read_bytes()
        self.event("PostToolUseFailure", "make test", FIRST, "toolu_1",
                   error="Exit code 2\nmake: *** No rule to make target `test'.  Stop.")
        self.event("PostToolUse", self.good, FIRST, "toolu_2",
                   tool_response={"stdout": "", "stderr": ""})
        self.assertEqual(store.read_bytes(), saved)
        # A redelivered PreToolUse keeps the same decision.
        for _ in range(2):
            got = self.event("PreToolUse", "make test", SECOND, "toolu_9")
            self.assertEqual(got["permissionDecision"], "deny")

    def test_old_command_returning_retires_the_fix(self):
        self.learn()
        makefile = self.project / "Makefile"
        original = makefile.read_text()
        makefile.write_text(original + "\ntest:\n\t@echo ok\n")
        self.assertEqual(self.bash("make test", SECOND)[0], "passed")
        self.assertEqual(self.fixes(), [])
        self.assertIn("exists again", self.fixes("retired")[0]["retired"]["evidence"])

    def test_replacement_removed_or_failing_later(self):
        self.learn()
        makefile = self.project / "Makefile"
        original = makefile.read_text()
        makefile.write_text("other:\n\t@true\n")
        self.assertEqual(self.prompt("Run the tests."), "")
        self.assertIn("no longer defined", self.fixes("retired")[0]["retired"]["evidence"])
        makefile.write_text(original)
        self.assertIn(self.good, self.prompt("Run the tests."))
        self.event("PostToolUseFailure", self.good, SECOND, "z",
                   error="Exit code 2\nmake: *** No rule to make target `%s'.  Stop."
                   % self.made["check_target"])
        self.assertTrue(self.fixes("retired")[0]["retired"]["final"])

    def test_newer_replacement_supersedes(self):
        self.learn()
        makefile = self.project / "Makefile"
        makefile.write_text(makefile.read_text() + "\nproof-all:\n\t@echo ok\n")
        self.bash("make test", SECOND)  # redirected once
        self.bash("make test", SECOND)
        self.bash("make proof-all", SECOND)
        (rule,) = self.fixes()
        self.assertEqual(rule["recovery"]["good"]["cmd"], "make proof-all")
        self.assertEqual(len(self.fixes("superseded")), 1)


class SensitiveTest(RecoveryBase):
    def test_arguments_and_output_are_never_retained(self):
        canaries = ["Zq81kLm0Pw7rTt", "plainword-canary", "hunter-otter"]
        error = "Exit code 2\nmake: *** No rule to make target `test'.  Stop.\npassword=" \
            + canaries[2]
        for number, command in enumerate((
                "API_TOKEN=%s make test" % canaries[0],
                "make test PASSWORD=%s" % canaries[1],
                "curl -H 'Authorization: %s' x" % canaries[0],
                "python3 deploy.py %s" % canaries[1],
                "make test")):
            self.event("PostToolUseFailure", command, FIRST, "s%d" % number, error=error)
        self.event("PostToolUse", self.good, FIRST, "ok", tool_response={
            "stdout": "confidential: " + canaries[2], "stderr": ""})
        self.assertEqual(len(self.fixes()), 1)
        blob = self.every_byte()
        for canary in canaries:
            self.assertNotIn(canary.encode(), blob)

    def test_nothing_written_for_unrelated_events(self):
        self.bash("ls")
        self.bash(self.good)
        self.assertFalse((self.project / ".projectdna").exists())

    def test_failure_file_holds_no_output(self):
        self.bash("make test")
        saved = json.loads((self.project / ".projectdna" / "failures.json").read_text())
        self.assertEqual(sorted(saved["failures"][0]), sorted(
            ["cmd", "dir", "family", "session", "event", "time", "intents", "suggested", "class"]))
        self.assertNotIn("No rule", json.dumps(saved))


if __name__ == "__main__":
    unittest.main()
