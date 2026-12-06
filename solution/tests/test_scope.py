"""J3: the right place, task and action, judged from real hook output."""
import json
import os
import shutil
import unittest

from test_capture import SESSION, Base, fixture

CLAIM = "use UTC"


class ScopeBase(Base):
    def tool(self, tool, project=None, session=SESSION, cwd=None, **tool_input):
        out = self.hook(project, hook_event_name="PreToolUse", tool_name=tool,
                        tool_input=tool_input, session_id=session,
                        cwd=str(cwd or project or self.project))
        if out:
            self.assertNotIn("permissionDecision", out)  # context only
        return (out or {}).get("additionalContext", "")

    def fresh(self, tool, **kwargs):
        """One tool call in a session that has been told nothing yet."""
        self.count = getattr(self, "count", 0) + 1
        return self.tool(tool, session="fresh-%d" % self.count, **kwargs)


class ToolTimeTest(ScopeBase):
    def setUp(self):
        super().setUp()
        self.assertEqual(self.record().returncode, 0)
        self.inside = self.folder + "/format.py"
        self.sibling = self.made["sibling"] + "/format.py"

    def test_target_first_known_at_tool_time(self):
        self.assertNotIn(CLAIM, self.ask("Add a footer to the thing the printer shows."))
        got = self.tool("Read", file_path=str(self.project / self.inside))
        self.assertIn(CLAIM, got)
        self.assertIn("night shift", got)
        # Told once per session, again after the context is rebuilt.
        self.assertEqual(self.tool("Edit", file_path=self.inside), "")
        self.hook(hook_event_name="SessionStart", source="compact", session_id=SESSION)
        self.assertIn(CLAIM, self.tool("Edit", file_path=self.inside))

    def test_nested_relative_and_shell_targets(self):
        folder = self.project / self.folder
        self.assertIn(CLAIM, self.fresh("Write", file_path="new.py", cwd=folder))
        self.assertIn(CLAIM, self.fresh("Bash", command="sed -i '' s/a/b/ format.py", cwd=folder))
        self.assertIn(CLAIM, self.fresh("Bash", command="cd %s && cat format.py" % self.folder))
        self.assertIn(CLAIM, self.fresh("Bash", command="echo ok\nrm -f ./%s" % self.inside))
        self.assertIn(CLAIM, self.fresh("Grep", pattern="x", path=self.folder))

    def test_sibling_outside_and_second_repo_stay_quiet(self):
        other = self.tmp / "desk2"
        fixture.create(other, seed=21)
        for tool, kwargs in (
                ("Edit", {"file_path": self.sibling}),
                ("Bash", {"command": "cat %s 2>/dev/null" % self.sibling}),
                ("Bash", {"command": "git log --oneline 2>&1"}),
                ("Edit", {"file_path": str(other / self.inside)}),
                ("Edit", {"file_path": "../desk2/" + self.inside}),
                ("Read", {"file_path": "README.md"})):
            self.assertEqual(self.fresh(tool, **kwargs), "", kwargs)
        self.assertEqual(self.tool("Edit", project=other, file_path=self.inside), "")
        self.assertFalse((other / ".projectdna").exists())

    def test_symlinks_resolve_to_the_real_target(self):
        outside = self.tmp / "elsewhere"
        shutil.copytree(self.project / self.folder, outside)
        os.symlink(outside, self.project / "away")
        os.symlink(self.project / self.folder, self.project / "alias")
        self.assertEqual(self.fresh("Read", file_path="away/format.py"), "")
        self.assertIn(CLAIM, self.fresh("Read", file_path="alias/format.py"))

    def test_same_folder_different_task(self):
        self.assertNotIn(CLAIM, self.ask("Rename a variable in " + self.inside))
        self.assertEqual(self.tool("Edit", file_path=self.inside), "")

    def test_a_question_about_the_named_file_is_not_other_work(self):
        # A task-limited rule still arrives when the prompt only looks at its exact folder or
        # file; only a request to change something else silences it (live J2/J3 failures).
        for prompt in ("Read %s and say in one line what it does. Do not edit anything.",
                       "Look at %s and tell me what render returns."):
            self.assertIn(CLAIM, self.ask(prompt % self.inside))
        self.assertNotIn(CLAIM, self.ask("What would you rename the variable `city` to in %s? "
                                         "Do not edit anything." % self.inside))
        self.assertNotIn(CLAIM, self.ask("Read %s and say what it does." % self.sibling))

    def test_named_file_from_a_subfolder_and_old_prefixed_sibling(self):
        out = self.hook(hook_event_name="UserPromptSubmit", session_id=SESSION,
                        cwd=str(self.project / self.folder),
                        prompt="Which zone for the shipping label timestamp in format.py?")
        self.assertIn(CLAIM, out["additionalContext"])
        self.assertNotIn(CLAIM, self.ask("Which zone for the label timestamp in %s?"
                                         % self.sibling))

    def test_action_limit(self):
        self.record(scope={"paths": [self.folder], "actions": ["edit"]},
                    key="labels.freeze", claim="Leave these labels alone.")
        claim = "Leave these labels alone"
        self.assertNotIn(claim, self.fresh("Bash", command="python3 " + self.inside))
        self.assertIn(claim, self.fresh("Read", file_path=self.inside))
        self.assertIn(claim, self.fresh("Edit", file_path=self.inside))
        self.assertIn(claim, self.fresh("Bash", command="rm -rf " + self.folder))
        self.assertEqual(self.record(scope={"actions": ["deploy"]}).returncode, 1)

    def test_foreign_paths_in_a_copied_store_never_widen_a_rule(self):
        path = self.project / ".projectdna" / "memory.json"
        data = json.loads(path.read_text())
        data["rules"][0]["scope"]["paths"] = [str(self.tmp / "other-repo" / self.folder)]
        path.write_text(json.dumps(data))
        self.assertEqual(self.ask("Which zone for the shipping label timestamp?"), "")
        self.assertEqual(self.fresh("Edit", file_path=self.inside), "")

    def test_session_file_holds_ids_only(self):
        self.ask("Which zone for the shipping label timestamp? zebra-marker")
        text = (self.project / ".projectdna" / "sessions.json").read_text()
        self.assertEqual(json.loads(text),
                         {"sessions": {SESSION: {"shown": ["r1"], "other_work": []}}})


if __name__ == "__main__":
    unittest.main()
