"""J2: rules stay while their condition is open, and stop once the checkout proves otherwise."""
import json
import unittest

from test_capture import fixture
from test_scope import ScopeBase

CLAIM = "Leave the label formatter alone."


class ExpiryBase(ScopeBase):
    def setUp(self):
        super().setUp()
        self.source = self.folder + "/format.py"

    def freeze(self, until=None, paths=None, **changes):
        done = self.record(key="labels.freeze", claim=CLAIM, until=until, rationale="audit week",
                           scope={"paths": [self.source] if paths is None else paths}, **changes)
        self.assertEqual(done.returncode, 0, done.stderr)

    def commit(self, message="change"):
        fixture.git(self.project, "add", "-A")
        fixture.git(self.project, "commit", "-q", "-m", message)

    def active(self, path=None):
        """What a brand new process says just before the first edit of `path`."""
        return CLAIM in self.fresh("Edit", file_path=path or self.source)

    def rule(self):
        return self.rules()[-1]


class ConditionTest(ExpiryBase):
    def test_release_tag_ends_the_freeze_and_similar_tags_do_not(self):
        self.freeze({"kind": "release", "version": "9.0", "text": "until release 9.0 ships"})
        for tag in ("v9.0.0-rc1", "v9.1", "v19.0", "build-9.0"):
            fixture.git(self.project, "tag", tag)
        self.assertTrue(self.active())
        fixture.git(self.project, "tag", "v9.0.0")
        self.assertFalse(self.active())  # discovered lazily, before the first tool use
        rule = self.rule()
        self.assertEqual(rule["status"], "retired")
        self.assertIn("refs/tags/v9.0.0", rule["retired"]["evidence"])
        self.assertNotIn(CLAIM, self.ask("Change the label formatter in " + self.source))
        inspect = self.run_script("inspect", "").stdout
        self.assertIn("Retired", inspect)
        self.assertIn("refs/tags/v9.0.0", inspect)

    def test_marker_and_manifest_changed_outside_claude(self):
        flags = self.project / "release.cfg"
        flags.write_text("stage = frozen\n")
        self.freeze({"kind": "marker", "path": "release.cfg", "key": "stage", "value": "shipped"})
        flags.write_text("# stage = shipped\nstage   =  'frozen'  # cosmetic\n")
        self.assertTrue(self.active())
        flags.write_text("stage = shipped\n")
        self.assertFalse(self.active())

    def test_version_file(self):
        self.freeze({"kind": "version", "path": "VERSION", "version": "9.0"})
        (self.project / "VERSION").write_text("8.9.1\n")
        self.assertTrue(self.active())
        (self.project / "VERSION").write_text("9.0.0\n")
        self.assertFalse(self.active())

    def test_branch_switch_revalidates(self):
        self.freeze({"kind": "file_exists", "path": "SHIPPED"})
        fixture.git(self.project, "checkout", "-q", "-b", "release")
        (self.project / "SHIPPED").write_text("yes\n")
        self.commit()
        self.assertFalse(self.active())
        fixture.git(self.project, "checkout", "-q", "main")
        self.assertTrue(self.active())
        fixture.git(self.project, "checkout", "-q", "release")
        self.assertFalse(self.active())

    def test_expiry_is_final_on_the_same_line_of_history(self):
        self.freeze({"kind": "file_exists", "path": "SHIPPED"})
        (self.project / "SHIPPED").write_text("yes\n")
        self.assertFalse(self.active())
        (self.project / "SHIPPED").unlink()
        self.assertFalse(self.active())

    def test_merged_branch(self):
        fixture.git(self.project, "checkout", "-q", "-b", "feature/footer")
        (self.project / "footer.txt").write_text("x\n")
        self.commit()
        fixture.git(self.project, "checkout", "-q", "main")
        self.freeze({"kind": "merged", "ref": "feature/footer"})
        self.assertTrue(self.active())
        fixture.git(self.project, "merge", "-q", "--no-ff", "-m", "merge", "feature/footer")
        self.assertFalse(self.active())

    def test_unverifiable_condition_stays_until_a_person_ends_it(self):
        self.freeze("until the customer signs off")
        got = self.fresh("Edit", file_path=self.source)
        self.assertIn("cannot be checked automatically", got)
        done = self.record(key="labels.freeze", status="ended", scope={},
                           claim="The customer signed off.", rationale=None)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)["outcome"], "retired")
        self.assertFalse(self.active())
        self.assertEqual(self.rule()["retired"]["by"], "user")
        self.assertEqual(self.record(key="no.such", status="ended", scope={}).returncode, 1)

    def test_already_true_or_malformed_condition_is_refused(self):
        for until in ({"kind": "file_exists", "path": "VERSION"}, {"kind": "magic"},
                      {"kind": "file_exists", "path": "../x"}, {"kind": "tag"},
                      {"kind": "merged", "ref": "--all"},
                      {"kind": "marker", "path": "a.cfg", "key": "password", "value": "x"}):
            self.assertEqual(self.record(until=until).returncode, 1, until)
        self.assertEqual(self.rules(), [])


class MovementTest(ExpiryBase):
    def setUp(self):
        super().setUp()
        path = self.project / self.source
        path.write_text(path.read_text() + "\n\ndef footer(city):\n    return city\n"
                        "\n\ndef header(number):\n    return number\n")
        self.commit("longer formatter")
        self.body = path.read_text()
        self.target = self.folder + "/render.py"

    def move(self, target, commit=True):
        (self.project / target).parent.mkdir(parents=True, exist_ok=True)
        fixture.git(self.project, "mv", self.source, target)
        if commit:
            self.commit("move")

    def test_cosmetic_edit_and_unrelated_rename_keep_it(self):
        self.freeze()
        (self.project / self.source).write_text(self.body.replace("\n\n", "\n\n\n"))
        fixture.git(self.project, "mv", "README.md", "NOTES.md")
        self.commit()
        self.assertTrue(self.active())
        self.assertNotIn("moved", self.rule())

    def test_rename_rescopes_and_survives_later_edits(self):
        self.freeze()
        self.move(self.target)
        self.assertTrue(self.active(self.target))
        self.assertFalse(self.active())
        rule = self.rule()
        self.assertEqual(rule["moved"]["paths"], [self.target])
        self.assertIn("renamed to " + self.target, rule["moved"]["evidence"])
        (self.project / self.target).write_text("# new heading\n" * 3 + self.body)
        self.commit()
        self.assertTrue(self.active(self.target))
        fixture.git(self.project, "checkout", "-q", "HEAD~2")  # before the move
        self.assertTrue(self.active())

    def test_uncommitted_move_with_old_path_reused(self):
        self.freeze()
        (self.project / self.source).rename(self.project / self.target)
        (self.project / self.source).write_text("import os\nNAME = os.sep\nprint(NAME)\n")
        self.assertTrue(self.active(self.target))
        self.assertFalse(self.active())

    def test_deleted_with_similar_text_in_an_archive_retires(self):
        archive = self.project / "archive"
        archive.mkdir()
        (archive / "format.py").write_text(self.body)
        self.commit("archived copy")
        self.freeze()
        fixture.git(self.project, "rm", "-q", self.source)
        self.commit()
        self.assertFalse(self.active())
        self.assertFalse(self.active("archive/format.py"))
        self.assertIn("no longer exists", self.rule()["retired"]["evidence"])

    def test_move_into_an_archive_retires(self):
        self.freeze()
        self.move("legacy/format.py")
        self.assertFalse(self.active("legacy/format.py"))
        self.assertIn("archived", self.rule()["retired"]["evidence"])

    def test_reused_path_retires_and_returns_with_its_branch(self):
        self.freeze()
        fixture.git(self.project, "checkout", "-q", "-b", "rewrite")
        (self.project / self.source).write_text("import os\nNAME = os.sep\nprint(NAME)\n")
        self.commit()
        self.assertFalse(self.active())
        self.assertIn("unrelated content", self.rule()["retired"]["evidence"])
        fixture.git(self.project, "checkout", "-q", "main")
        self.assertTrue(self.active())

    def test_renamed_directory(self):
        self.freeze(paths=[self.folder])
        fixture.git(self.project, "mv", self.folder, "printing")
        self.commit()
        self.assertTrue(self.active("printing/format.py"))
        self.assertEqual(self.rule()["moved"]["paths"], ["printing"])
        # A correction at the new place replaces the rule instead of adding a second one.
        self.record(key="labels.freeze", claim="Edit the formatter only with review.",
                    scope={"paths": ["printing"]})
        self.assertEqual([r["status"] for r in self.rules()], ["superseded", "agreed"])


if __name__ == "__main__":
    unittest.main()
