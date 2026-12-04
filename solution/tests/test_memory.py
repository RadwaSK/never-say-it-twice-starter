"""Teach in one session, recall in another, through the real entry points.

Interface under test:
  * `scripts/projectdna.py record` reads one typed observation as JSON on stdin.
  * The UserPromptSubmit command registered in `hooks/hooks.json` reads the hook
    event on stdin and answers with `hookSpecificOutput.additionalContext`.
Each call is a separate process, so nothing survives except what is on disk.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN / "dev"))
import fixture  # noqa: E402


class TeachThenRecallTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="projectdna test ")
        self.addCleanup(self.tmp.cleanup)
        self.made = fixture.create(Path(self.tmp.name) / "desk", seed=11)
        self.project = self.made["path"]
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("PROJECTDNA_")}
        self.env.update(CLAUDE_PLUGIN_ROOT=str(PLUGIN), CLAUDE_PROJECT_DIR=self.project,
                        PYTHONDONTWRITEBYTECODE="1")

    def run_command(self, command, payload, shell=False):
        done = subprocess.run(command, input=json.dumps(payload), shell=shell, env=self.env,
                              cwd=self.project, capture_output=True, text=True, timeout=20)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def recall(self, session, prompt):
        registry = PLUGIN / "hooks" / "hooks.json"
        self.assertTrue(registry.is_file(),
                        "no hooks registered yet: a new session cannot recall any agreement")
        event = {"hook_event_name": "UserPromptSubmit", "session_id": session,
                 "cwd": self.project, "prompt": prompt}
        context = []
        for group in json.loads(registry.read_text())["hooks"]["UserPromptSubmit"]:
            for hook in group["hooks"]:
                out = self.run_command(hook["command"], event, shell=True).strip()
                if out:
                    context.append(json.loads(out)["hookSpecificOutput"]["additionalContext"])
        return "\n".join(context)

    def test_new_session_recalls_scoped_decision_and_reason(self):
        folder = self.made["folder"]
        claim = "Shipping label timestamps use UTC."
        reason = "the night shift spans time zones"
        writer = PLUGIN / "scripts" / "projectdna.py"
        if writer.is_file():
            self.run_command([sys.executable, "-B", str(writer), "record"], {
                "session_id": "session-a",
                "key": "shipping-label.timezone",
                "claim": claim,
                "status": "agreed",
                "speaker": "user",
                "rationale": reason,
                "scope": {"paths": [folder], "task": "shipping labels"},
                "source": "user prompt",
            })

        got = self.recall("session-b", "I am adding a time stamp to the shipping label code "
                                       "in %s. Which zone should it be in?" % folder)
        self.assertIn(claim, got)
        self.assertIn(reason, got)
        self.assertIn(folder, got)
        quiet = self.recall("session-c", "Fix a typo in the README title.")
        self.assertNotIn(claim, quiet)


if __name__ == "__main__":
    unittest.main()
