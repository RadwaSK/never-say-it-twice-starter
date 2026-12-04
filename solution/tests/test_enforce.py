"""J6 and the inspect view: real hook output, real side effects."""
import json
import subprocess
import sys
import unittest

from test_capture import SCRIPT, Base, fixture

RUN_RULE = "- Never run `python3 tools/rebuild.py` directly; use `make manifest`.\n"


class GuardBase(Base):
    def setUp(self):
        super().setUp()
        self.number = 0

    def write(self, text, name="CLAUDE.md"):
        path = self.project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def call(self, tool="Bash", ident=None, cwd=None, **tool_input):
        self.number += 1
        out = self.hook(hook_event_name="PreToolUse", tool_name=tool, tool_input=tool_input,
                        tool_use_id=ident or "toolu_%d" % self.number,
                        session_id="guard-%d" % self.number, cwd=str(cwd or self.project))
        return out or {}

    def denied(self, out):
        return out.get("permissionDecision") == "deny"

    def execute(self, command, **kwargs):
        """Run the command only if the hook lets it through, as the host would."""
        out = self.call(command=command, **kwargs)
        if not self.denied(out):
            subprocess.run(command.replace("python3", sys.executable), shell=True,
                           cwd=self.project, check=True, capture_output=True)
        return out

    def runs(self):
        path = self.project / self.made["run_counter"]
        return len(path.read_text().splitlines()) if path.exists() else 0


class RunGuardTest(GuardBase):
    def test_warn_then_deny_before_execution_and_alternative_works(self):
        self.write(RUN_RULE)
        first = self.execute("python3 tools/rebuild.py")
        self.assertIn("next attempt will be denied", first["additionalContext"])
        self.assertNotIn("permissionDecision", first)
        before = self.runs()
        second = self.execute("python3 -B ./tools/rebuild.py")
        self.assertTrue(self.denied(second))
        reason = second["permissionDecisionReason"]
        self.assertIn("CLAUDE.md:1", reason)
        self.assertIn("make manifest", reason)
        self.assertEqual(self.runs(), before)
        self.assertEqual(self.execute("make manifest"), {})
        self.assertEqual(self.runs(), before + 1)

    def test_spellings_match_and_harmless_mentions_do_not(self):
        self.write(RUN_RULE)
        self.execute("python3 tools/rebuild.py")
        for command in ("cd tools && python3 rebuild.py", "python3 -m tools.rebuild",
                        "bash -c 'python3 tools/rebuild.py'", "FOO=1 ./tools/rebuild.py"):
            self.assertTrue(self.denied(self.call(command=command)), command)
        for command in ("cat tools/rebuild.py", "echo 'python3 tools/rebuild.py'",
                        "grep -n run tools/rebuild.py", "git log -- tools/rebuild.py",
                        "cat <<EOF\npython3 tools/rebuild.py\nEOF", "python3 -c 'print(1)'",
                        "make manifest"):
            self.assertEqual(self.call(command=command), {}, command)
        self.assertEqual(self.call("Read", file_path="tools/rebuild.py"), {})

    def test_retried_callback_does_not_escalate(self):
        self.write(RUN_RULE)
        for _ in range(3):
            out = self.call(ident="toolu_same", command="python3 tools/rebuild.py")
            self.assertFalse(self.denied(out))
        self.assertTrue(self.denied(self.call(command="python3 tools/rebuild.py")))

    def test_removing_or_rewording_the_line_lifts_the_block(self):
        self.write(RUN_RULE)
        self.call(command="python3 tools/rebuild.py")
        self.assertTrue(self.denied(self.call(command="python3 tools/rebuild.py")))
        self.write("- Run `python3 tools/rebuild.py` whenever you like.\n")
        self.assertEqual(self.call(command="python3 tools/rebuild.py"), {})

    def test_quotes_fences_and_work_log_bind_nothing(self):
        self.write("> Never run `make manifest`.\n```\nNever run `make manifest`.\n```\n"
                   "<work-log>\nNever run `make manifest`.\n</work-log>\n"
                   'The old guide said "never run `make manifest`".\n')
        for _ in range(3):
            self.assertEqual(self.call(command="make manifest"), {})
        self.assertFalse((self.project / ".projectdna").exists())

    def test_uncheckable_condition_only_warns(self):
        self.write("- Don't run `make manifest` without asking.\n")
        for _ in range(3):
            out = self.call(command="make manifest")
            self.assertIn("warning only", out["additionalContext"])
            self.assertNotIn("permissionDecision", out)


class EditGuardTest(GuardBase):
    def test_protected_folder_sibling_and_reads(self):
        folder, sibling = self.made["folder"], self.made["sibling"]
        self.write("Leave `%s/` alone; the layout is under review.\n" % folder)
        inside = folder + "/format.py"
        self.call("Edit", file_path=inside)
        self.assertTrue(self.denied(self.call("Write", file_path=str(self.project / inside))))
        for command in ("rm %s" % inside, "echo x >> %s" % inside, "sed -i.bak s/a/b/ " + inside,
                        "cp README.md %s/" % folder):
            self.assertTrue(self.denied(self.call(command=command)), command)
        for out in (self.call("Edit", file_path=sibling + "/format.py"),
                    self.call(command="rm %s/format.py" % sibling),
                    self.call(command="cp %s /dev/null" % inside),
                    self.call(command="python3 " + inside)):
            self.assertEqual(out, {})
        self.assertNotIn("permissionDecision", self.call("Read", file_path=inside))

    def test_nested_instruction_file_is_scoped(self):
        folder, sibling = self.made["folder"], self.made["sibling"]
        self.write("- format.py must not be edited by hand.\n", folder + "/CLAUDE.md")
        self.call("Edit", file_path=folder + "/format.py")
        self.assertTrue(self.denied(self.call("Edit", file_path=folder + "/format.py")))
        self.assertEqual(self.call("Edit", file_path=sibling + "/format.py"), {})

    def test_release_ends_a_written_rule_after_escalation(self):
        self.write("- Do not edit `README.md` until release 9.0.0 ships.\n")
        self.call("Edit", file_path="README.md")
        self.assertTrue(self.denied(self.call("Edit", file_path="README.md")))
        fixture.git(self.project, "tag", "v9.0.0")
        self.assertEqual(self.call("Edit", file_path="README.md"), {})


class NarrowReadingTest(GuardBase):
    def test_limits_on_content_do_not_freeze_the_file(self):
        self.write("- Never change the function signature in `README.md`.\n"
                   "- Don't remove tests from `tests/`.\n"
                   "- Do not add print calls to `VERSION`.\n")
        for path in ("README.md", "tests/test_format.py", "VERSION"):
            for _ in range(3):
                self.assertEqual(self.call("Edit", file_path=path), {}, path)

    def test_qualified_prohibition_only_warns_and_common_forms_bind(self):
        self.write("- Never edit `VERSION` on a feature branch.\n"
                   "- Files in `tests/` must never be edited by hand.\n"
                   "- Run `make manifest` instead of running the script tools/rebuild.py.\n")
        for _ in range(3):
            self.assertNotIn("permissionDecision", self.call("Edit", file_path="VERSION"))
        for kwargs in ({"tool": "Edit", "file_path": "tests/test_format.py"},
                       {"command": "python3 tools/rebuild.py"}):
            self.call(**kwargs)
            self.assertTrue(self.denied(self.call(**kwargs)), kwargs)
        self.assertEqual(self.call(command="make manifest"), {})


class RecordedGuardTest(GuardBase):
    def forbid(self, **extra):
        done = self.record(key="manifest.rebuild", claim="Rebuild the manifest only through make.",
                           scope={}, forbid={"action": "run", "targets": ["python3 tools/rebuild.py"]},
                           **extra)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_learned_rule_blocks_until_retired_and_inspect_explains(self):
        out = self.inspect()
        self.assertIn("0 record(s)", out)
        self.assertIn("Enforced prohibitions: 0", out)
        self.forbid()
        self.call(command="python3 tools/rebuild.py")
        self.assertTrue(self.denied(self.call(command="python3 tools/rebuild.py")))
        out = self.inspect()
        for text in ("Active:", "night shift", "Next attempt: deny", "manifest.rebuild"):
            self.assertIn(text, out)
        self.assertEqual(self.record(key="manifest.rebuild", status="ended", scope={},
                                     claim="No longer needed.").returncode, 0)
        self.assertEqual(self.call(command="python3 tools/rebuild.py"), {})
        out = self.inspect()
        self.assertIn("History, not in effect", out)
        self.assertIn("Enforced prohibitions: 0", out)

    def inspect(self):
        return subprocess.run([sys.executable, "-B", SCRIPT, "inspect", "--project",
                               str(self.project)], capture_output=True, text=True, check=True).stdout


if __name__ == "__main__":
    unittest.main()
