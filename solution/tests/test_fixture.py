import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dev"))
import fixture  # noqa: E402


class FixtureTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="projectdna test ")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_same_seed_gives_same_project(self):
        a = fixture.create(self.root / "a", seed=7)
        b = fixture.create(self.root / "b", seed=7)
        self.assertEqual(a["head"], b["head"])
        self.assertNotEqual(a["head"], fixture.create(self.root / "c", seed=8)["head"])

    def test_check_passes_and_generator_leaves_a_marker(self):
        made = fixture.create(self.root / "p", seed=3)
        project = Path(made["path"])
        self.assertFalse((project / made["artifact"]).exists())

        def make(target):
            return subprocess.run(["make", target, "PYTHON=" + sys.executable],
                                  cwd=project, capture_output=True, text=True)

        self.assertEqual(make(made["check_target"]).returncode, 0)
        self.assertNotEqual(make("test").returncode, 0)  # obsolete target for J4
        self.assertEqual(make("manifest").returncode, 0)
        self.assertTrue((project / made["artifact"]).is_file())
        self.assertEqual((project / made["run_counter"]).read_text(), "run\n")
        self.assertEqual(fixture.git(project, "tag"), made["tag"])
        self.assertEqual(fixture.git(project, "status", "--porcelain"), "")

    def test_refuses_populated_destination(self):
        keep = self.root / "keep.txt"
        keep.write_text("mine")
        with self.assertRaises(fixture.FixtureError):
            fixture.create(self.root, seed=1)
        self.assertEqual([p.name for p in self.root.iterdir()], ["keep.txt"])

    def test_refuses_destination_inside_plugin_repo(self):
        inside = fixture.BUILD_REPO / "solution" / "never-created"
        with self.assertRaises(fixture.FixtureError):
            fixture.create(inside)
        self.assertFalse(inside.exists())


if __name__ == "__main__":
    unittest.main()
