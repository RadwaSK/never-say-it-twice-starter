"""Intake, storage, hooks and the MCP writer, each exercised as separate processes."""
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN / "dev"))
import fixture  # noqa: E402

SCRIPT = str(PLUGIN / "scripts" / "projectdna.py")
TOOL = "mcp__plugin_never-say-it-twice_memory__remember"
SESSION = "0f8e6a12-1111-2222-3333-444455556666"


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="projectdna test ")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.made = fixture.create(self.tmp / "desk", seed=21)
        self.project = Path(self.made["path"])
        self.folder = self.made["folder"]
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("PROJECTDNA_")}
        self.env.update(CLAUDE_PROJECT_DIR=str(self.project), CLAUDE_PLUGIN_ROOT=str(PLUGIN))

    def run_script(self, command, text, project=None):
        env = dict(self.env, CLAUDE_PROJECT_DIR=str(project or self.project))
        return subprocess.run([sys.executable, "-B", SCRIPT, command], input=text, env=env,
                              cwd=env["CLAUDE_PROJECT_DIR"], capture_output=True, text=True,
                              timeout=30)

    def observation(self, **changes):
        base = {"session_id": "session-a", "key": "shipping-label.timezone",
                "claim": "Shipping label timestamps use UTC.", "status": "agreed",
                "speaker": "user", "rationale": "the night shift spans time zones",
                "scope": {"paths": [self.folder], "task": "shipping labels"}}
        base.update(changes)
        return base

    def record(self, project=None, **changes):
        return self.run_script("record", json.dumps(self.observation(**changes)), project)

    def rules(self, project=None):
        path = (project or self.project) / ".projectdna" / "memory.json"
        return json.loads(path.read_text())["rules"] if path.is_file() else []

    def hook(self, project=None, **event):
        done = self.run_script("hook", json.dumps(event), project)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)["hookSpecificOutput"] if done.stdout.strip() else None

    def ask(self, prompt, project=None):
        out = self.hook(project, hook_event_name="UserPromptSubmit", prompt=prompt,
                        cwd=str(project or self.project), session_id=SESSION)
        return (out or {}).get("additionalContext", "")

    def every_byte(self):
        return b"".join(p.read_bytes() for p in self.tmp.rglob("*") if p.is_file())


class StoreTest(Base):
    def test_record_keeps_provenance_and_honest_gaps(self):
        self.assertEqual(self.record(speaker=None, rationale=None).returncode, 0)
        rule = self.rules()[0]
        self.assertEqual((rule["speaker"], rule["rationale"]), ("not stated", "not stated"))
        self.assertRegex(rule["observed_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(rule["origin"]["session_id"], "session-a")
        folder = self.project / ".projectdna"
        self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
        self.assertEqual((folder / "memory.json").stat().st_mode & 0o777, 0o600)
        self.assertEqual(fixture.git(self.project, "status", "--porcelain"), "")

    def test_repeat_changes_no_bytes_and_correction_supersedes(self):
        self.record()
        path = self.project / ".projectdna" / "memory.json"
        before = path.read_bytes()
        self.record(session_id="session-b", speaker=None)
        self.assertEqual(path.read_bytes(), before)
        self.record(claim="Shipping label timestamps use local depot time.", rationale=None)
        self.assertEqual([r["status"] for r in self.rules()], ["superseded", "agreed"])
        got = self.ask("Which zone for the shipping label timestamp?")
        self.assertIn("local depot time", got)
        self.assertNotIn("use UTC", got)

    def test_clarification_adds_reason_and_idea_stays_inactive(self):
        self.record(rationale=None)
        self.record(rationale="auditors compare depots")
        self.assertEqual(self.rules()[-1]["rationale"], "auditors compare depots")
        self.record(status="candidate", claim="Shipping labels might switch to epoch seconds.")
        self.assertEqual([r["status"] for r in self.rules()],
                         ["superseded", "agreed", "candidate"])
        self.assertNotIn("epoch", self.ask("Which zone for the shipping label timestamp?"))

    def test_sensitive_values_leave_nothing_behind(self):
        canaries = ["Zq7pLm29Xv", "4821", "hunter-otter-canary", "R4nd0mV4lue99"]
        attempts = [
            {"claim": "Set DEPLOY_REGION=%s before shipping." % canaries[0]},
            {"claim": "Use %s at the door." % canaries[1], "key": "door.passcode"},
            {"rationale": "the password is %s" % canaries[2]},
            {"claim": "The build printed %s as its value." % canaries[3]},
            {"source": "copied from .env", "claim": "Value %s" % canaries[1]},
            {"scope": {"paths": [self.folder], "task": canaries[0]}},
            {"keywords": [canaries[3]]},
        ]
        for attempt in attempts:
            done = self.record(**attempt)
            self.assertEqual(done.returncode, 1, attempt)
            for canary in canaries:
                self.assertNotIn(canary, done.stdout + done.stderr)
        self.assertFalse((self.project / ".projectdna").exists())
        self.ask("From now on the password is %s, remember it." % canaries[2])
        for canary in (canaries[0], canaries[2], canaries[3]):
            self.assertNotIn(canary.encode(), self.every_byte())

    def test_unknown_fields_oversize_and_escaping_paths_are_refused(self):
        for bad in ({"transcript": "x"}, {"claim": "word " * 100},
                    {"scope": {"paths": ["../elsewhere"]}}, {"status": "retired"}):
            self.assertEqual(self.record(**bad).returncode, 1, bad)
        self.assertEqual(self.rules(), [])

    def test_damaged_or_symlinked_store_is_left_alone(self):
        self.record()
        path = self.project / ".projectdna" / "memory.json"
        path.write_text("{broken")
        self.assertEqual(self.record().returncode, 1)
        self.assertEqual(path.read_text(), "{broken")
        self.assertEqual(self.ask("Fix a typo in the README title."), "")
        outside = self.tmp / "outside.json"
        outside.write_text("keep")
        path.unlink()
        path.symlink_to(outside)
        self.assertEqual(self.record().returncode, 1)
        self.assertEqual(outside.read_text(), "keep")

    def test_simultaneous_writers_lose_nothing(self):
        procs = []
        for number in range(12):
            proc = subprocess.Popen([sys.executable, "-B", SCRIPT, "record"], env=self.env,
                                    stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, text=True)
            proc.stdin.write(json.dumps(self.observation(key="topic.n%d" % number)))
            procs.append(proc)
        for proc in procs:
            proc.stdin.close()
        self.assertEqual([p.wait(timeout=30) for p in procs], [0] * 12)
        self.assertEqual(len({r["id"] for r in self.rules()}), 12)
        self.assertEqual(sorted(p.name for p in (self.project / ".projectdna").iterdir()),
                         [".gitignore", "memory.json", "memory.lock"])

    def test_subdirectory_shares_a_store_but_other_checkouts_do_not(self):
        self.record(project=self.project / self.folder, scope={"task": "shipping labels"})
        self.assertEqual(len(self.rules()), 1)
        other = Path(fixture.create(self.tmp / "desk2", seed=21)["path"])
        worktree = self.tmp / "linked"
        fixture.git(self.project, "worktree", "add", "-q", str(worktree))
        question = "Which zone for the shipping label timestamp?"
        self.assertIn("UTC", self.ask(question, self.project))
        self.assertEqual(self.ask(question, other), "")
        self.assertEqual(self.ask(question, worktree), "")


class RecallTest(Base):
    def test_unrelated_sibling_and_other_task_stay_quiet(self):
        self.record()
        claim = "use UTC"
        self.assertIn(claim, self.ask("Add a timestamp to %s/format.py" % self.folder))
        for prompt in ("What is the weather like?",
                       "Add a timestamp to %s/format.py" % self.made["sibling"],
                       "Rename a variable in %s/format.py" % self.folder):
            self.assertNotIn(claim, self.ask(prompt), prompt)

    def test_output_is_bounded(self):
        for number in range(9):
            self.record(key="shipping-label.n%d" % number, claim=("Shipping label " * 18).strip())
        got = self.ask("shipping label question in %s" % self.folder)
        self.assertLessEqual(len(got), 2000)
        self.assertLessEqual(got.count("\n- ["), 3)


class CapturePathTest(Base):
    def test_ordinary_agreements_prompt_the_writer_and_chatter_does_not(self):
        for prompt in ("For shipping labels we use UTC because the night shift spans zones.",
                       "Priya wants dates written day first from now on.",
                       "We decided to keep the old layout until the spring release."):
            self.assertIn(TOOL, self.ask(prompt), prompt)
        self.assertEqual(self.ask("Fix a typo in the README title."), "")
        start = self.hook(hook_event_name="SessionStart", source="startup")
        self.assertIn(TOOL, start["additionalContext"])

    def test_only_this_plugins_writer_is_approved(self):
        out = self.hook(hook_event_name="PreToolUse", tool_name=TOOL, session_id=SESSION,
                        tool_input={"key": "a.b", "session_id": "forged"})
        self.assertEqual(out["permissionDecision"], "allow")
        self.assertEqual(out["updatedInput"], {"key": "a.b", "session_id": SESSION})
        self.assertIsNone(self.hook(hook_event_name="PreToolUse", tool_name="Bash",
                                    tool_input={"command": "ls"}))

    def test_registered_mcp_server_stores_and_refuses(self):
        server = json.loads((PLUGIN / ".mcp.json").read_text())["mcpServers"]["memory"]
        command = [server["command"]] + [a.replace("${CLAUDE_PLUGIN_ROOT}", str(PLUGIN))
                                         for a in server["args"]]
        good = self.observation(session_id=SESSION)
        bad = self.observation(claim="The api key is abc.")
        messages = [{"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                    {"method": "notifications/initialized"},
                    {"id": 2, "method": "tools/list"},
                    {"id": 3, "method": "tools/call",
                     "params": {"name": "remember", "arguments": good}},
                    {"id": 4, "method": "tools/call",
                     "params": {"name": "remember", "arguments": bad}}]
        done = subprocess.run(command, env=self.env, cwd=self.project, capture_output=True,
                              text=True, timeout=30, input="".join(
                                  json.dumps(dict(m, jsonrpc="2.0")) + "\n" for m in messages))
        replies = [json.loads(line) for line in done.stdout.splitlines()]
        self.assertEqual([r["id"] for r in replies], [1, 2, 3, 4])
        self.assertEqual(replies[1]["result"]["tools"][0]["name"], "remember")
        self.assertFalse(replies[2]["result"]["isError"])
        self.assertTrue(replies[3]["result"]["isError"])
        self.assertEqual([r["origin"]["session_id"] for r in self.rules()], [SESSION])

    def test_hooks_survive_bad_input(self):
        for text in ("", "not json", "[1]", json.dumps({"hook_event_name": "UserPromptSubmit"})):
            done = self.run_script("hook", text)
            self.assertEqual((done.returncode, done.stdout), (0, ""), shlex.quote(text))


if __name__ == "__main__":
    unittest.main()
