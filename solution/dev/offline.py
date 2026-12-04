"""Offline acceptance: the unit suite plus seeded scenarios through the registered hook commands.

No Claude session, account or network. The observations a session would submit are typed here,
so this proves the mechanisms, not that a model captures them from ordinary speech.
"""
import json
import random
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import common
from common import Failed, fixture, require, rules

SCRIPT = common.PLUGIN / "scripts" / "projectdna.py"
HOOKS = common.PLUGIN / "hooks" / "hooks.json"
WORDS = ["amber", "cobalt", "russet", "ivory", "saffron", "indigo", "heron", "walnut",
         "lantern", "otter", "thistle", "anvil"]


class Target:
    """A practice project driven the way the host drives the plugin."""

    def __init__(self, folder, seed):
        self.made = fixture.create(folder, seed=seed)
        self.path = Path(self.made["path"])
        self.rng = random.Random(seed)
        self.calls = 0

    def phrase(self):
        return " ".join(self.rng.sample(WORDS, 2))

    def env(self):
        return common.clean_env({"CLAUDE_PROJECT_DIR": str(self.path),
                                 "CLAUDE_PLUGIN_ROOT": str(common.PLUGIN),
                                 "PYTHONDONTWRITEBYTECODE": "1"})

    def process(self, command, payload, shell=False):
        return subprocess.run(command, input=json.dumps(payload), shell=shell, env=self.env(),
                              cwd=self.path, capture_output=True, text=True, timeout=30)

    def record(self, **fields):
        data = {"session_id": "session-a", "status": "agreed", "speaker": "user"}
        data.update(fields)
        return self.process([sys.executable, "-B", str(SCRIPT), "record"], data).returncode == 0

    def event(self, name, tool=None, session="session-b", **fields):
        """Run every command hooks.json registers for this event and tool."""
        event = dict(fields, hook_event_name=name, session_id=session, cwd=str(self.path))
        if tool:
            self.calls += 1
            event.update(tool_name=tool)
            event.setdefault("tool_use_id", "toolu_%d" % self.calls)
        found = {}
        for group in json.loads(HOOKS.read_text())["hooks"].get(name, []):
            if tool and not re.fullmatch(group.get("matcher", ".*"), tool):
                continue
            for hook in group["hooks"]:
                done = self.process(hook["command"], event, shell=True)
                require(done.returncode == 0, "a hook exited %d" % done.returncode)
                if done.stdout.strip():
                    found.update(json.loads(done.stdout)["hookSpecificOutput"])
        return found

    def ask(self, prompt, session="session-b"):
        return self.event("UserPromptSubmit", prompt=prompt, session=session).get(
            "additionalContext", "")

    def bash(self, command, session="session-b", **fields):
        return self.event("PreToolUse", "Bash", session, tool_input={"command": command}, **fields)

    def shell(self, command, session="session-a"):
        """Really run a command and report it to the matching post-tool hook."""
        done = subprocess.run(command, shell=True, cwd=self.path, capture_output=True, text=True,
                              env=self.env(), timeout=60)
        if done.returncode:
            self.event("PostToolUseFailure", "Bash", session, tool_input={"command": command},
                       error="Exit code %d\n%s%s" % (done.returncode, done.stderr, done.stdout))
        else:
            self.event("PostToolUse", "Bash", session, tool_input={"command": command},
                       tool_response={"stdout": done.stdout, "stderr": done.stderr,
                                      "interrupted": False})
        return done.returncode

    def commit(self, message):
        fixture.git(self.path, "add", "-A")
        fixture.git(self.path, "commit", "-q", "-m", message)

    def write(self, name, text):
        path = self.path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def runs(self):
        path = self.path / self.made["run_counter"]
        return len(path.read_text().splitlines()) if path.exists() else 0


def denied(out):
    return out.get("permissionDecision") == "deny"


# ---------------------------------------------------------------- jobs

def j1(t, variant):
    value, d = t.phrase(), t.made["domain"]
    speaker = ("user", "Priya", "user")[variant]
    require(t.record(key="%s.rush-tag" % d, claim="Tag rush %s manifests %s." % (d, value),
                     speaker=speaker, rationale="the loaders sort by it",
                     scope={"task": "rush manifests"}), "record refused")
    if variant == 2:
        value = t.phrase() + " twice"
        require(t.record(key="%s.rush-tag" % d, claim="Tag rush %s manifests %s." % (d, value),
                         rationale="two depots clashed", scope={"task": "rush manifests"}),
                "correction refused")
    got = t.ask("Which tag goes on a rush %s manifest?" % d)
    require(value in got and "Reason:" in got, "fresh session did not get value and reason")
    kept = rules(t.path)[-1]
    require(all(kept.get(n) for n in ("speaker", "observed_at", "rationale", "scope", "origin")),
            "record lacks provenance")
    require(t.record(key="%s.idea" % d, status="candidate", claim="Maybe tag them quartz moth.",
                     scope={"task": "rush manifests"}), "candidate refused")
    require("quartz moth" not in t.ask("Which tag goes on a rush %s manifest?" % d),
            "an undecided idea was recalled")


def j2(t, variant):
    folder, source = t.made["folder"], t.made["source"]
    if variant == 0:
        major = int(t.made["version"].split(".")[0]) + 1
        until = {"kind": "release", "version": "%d.0.0" % major}
    elif variant == 1:
        t.write("shipping.conf", "new_printer=false\n")
        t.commit("config")
        until = {"kind": "marker", "path": "shipping.conf", "key": "new_printer", "value": "true"}
    else:
        until = None
    fields = {"key": "labels.freeze", "claim": "Leave %s alone." % source,
              "rationale": "a promise to the dock", "scope": {"paths": [source]}}
    if until:
        fields["until"] = until
    require(t.record(**fields), "record refused")
    ident = "[r1 labels.freeze]"
    question = "What does %s do?" % source

    def read(session, path):
        return t.event("PreToolUse", "Read", session,
                       tool_input={"file_path": str(t.path / path)}).get("additionalContext", "")

    require(ident in read("before", source), "rule was not active before the change")
    # Changes that must not end it.
    if variant == 0:
        fixture.git(t.path, "tag", "v%d.0.0-rc1" % major)
    else:
        t.write(source, (t.path / source).read_text() + "\n# cosmetic note\n")
        t.commit("cosmetic")
    require(ident in t.ask(question, "control"), "a similar or cosmetic change retired the rule")
    if variant == 0:
        fixture.git(t.path, "tag", "v%d.0.0" % major)
    elif variant == 1:
        t.write("shipping.conf", "new_printer=true\n")
    else:
        fixture.git(t.path, "mv", source, t.made["movable_to"])
        t.commit("move")
    got = read("after", source if variant < 2 else t.made["movable_to"])
    rule = rules(t.path)[0]
    if variant < 2:
        require(ident not in got and rule["status"] == "retired" and rule["retired"]["evidence"],
                "rule was not retired with evidence before first use")
    else:
        require(ident in got and rule["moved"]["paths"] == [t.made["movable_to"]],
                "rule did not follow the rename")
        require(ident not in read("old", folder + "_old/format.py"), "the archive inherited it")


def j3(t, variant):
    folder, sibling = t.made["folder"], t.made["sibling"]
    value = t.phrase()
    require(t.record(key="labels.postcode", claim="Print postcodes with a trailing %s." % value,
                     rationale="the sorter needs it",
                     scope={"paths": [folder], "task": "postcodes" if variant == 1 else ""}),
            "record refused")

    def read(session, path):
        return t.event("PreToolUse", "Read", session,
                       tool_input={"file_path": str(t.path / path)}).get("additionalContext", "")

    if variant == 0:
        require(value in read("s1", folder + "/format.py"), "folder did not receive the rule")
    elif variant == 1:
        require(value in t.ask("Format the postcodes in %s/format.py" % folder, "s1"),
                "matching task did not receive the rule")
        require(value not in t.ask("Rename a variable in %s/format.py" % folder, "s2"),
                "another task received the rule")
    else:
        require(value not in t.ask("Open the formatter the test imports.", "s1"),
                "rule arrived before any target was known")
        require(value in read("s1", t.path / folder / "format.py"),
                "tool-time target did not receive the rule")
    require(value not in read("s3", sibling + "/format.py"), "sibling folder received it")
    other = Target(t.path.parent / ("second%d" % variant), t.made["seed"])
    require(value not in other.ask("Format the postcodes in %s/format.py" % folder),
            "second repository received it")


def j4(t, variant):
    domain, check = t.made["domain"], t.made["check_target"]
    if variant == 0:
        bad, good = "make test", "make " + check
    elif variant == 1:
        t.write("svc/Makefile", "check-svc:\n\t@echo ok\n")
        t.commit("service")
        bad, good = "make check-svc", "cd svc && make check-svc"
    else:
        t.write("scripts/test_all.sh", "echo ok\n")
        t.commit("script")
        bad, good = "sh scripts/run_tests.sh", "sh scripts/test_all.sh"
    require(t.shell("make no-such-%s" % domain, "lone") != 0, "expected a failure")
    require(t.shell("ls", "lone") == 0 and not [r for r in rules(t.path) if "recovery" in r],
            "an unrelated success created a fix")
    require(t.shell(bad) != 0, "the old command did not fail")
    require(t.shell(good) == 0, "the replacement did not pass")
    fixes = [r for r in rules(t.path) if "recovery" in r and r["status"] == "agreed"]
    require(len(fixes) == 1 and fixes[0]["rationale"], "no verified fix was recorded")
    got = t.ask("Run the tests." if variant != 1 else "Run the checks.", "fresh")
    require(good.split("&& ")[-1] in got, "fresh session was not told before acting")
    require(denied(t.bash(bad, "fresh2")), "the certain failure was not stopped once")


def j5(t, variant):
    old, new = t.phrase(), t.phrase() + " revised"
    name = t.made["folder"] + "/CLAUDE.md" if variant == 2 else "CLAUDE.md"
    stale = "- Manifest files use the prefix %s." % old
    block = "<work-log>\n- Manifest files use the prefix %s.\n</work-log>\n" % old
    body = "# Notes\nKeep commits short.\n\n%s\n%s- Dates are ISO.\n\n%s" % (
        stale, stale + "\n" if variant == 1 else "", block)
    t.write(name, body)
    if variant == 2:
        t.write("CLAUDE.md", "- Invoice files use the prefix %s.\n" % old)
    other = (t.path / "CLAUDE.md").read_bytes() if variant == 2 else None
    scope = {"paths": [t.made["folder"]]} if variant == 2 else {}
    require(t.record(key="manifest.prefix", claim="Manifest files use the prefix %s." % new,
                     rationale="the depot renamed it", scope=scope), "record refused")
    sys.path.insert(0, str(common.PLUGIN / "scripts"))
    import projectdna
    request = {"key": "manifest.prefix", "replaces": [stale], "file": name}
    preview = projectdna.edit_instruction(t.path, request)
    require("Preview" in preview and (t.path / name).read_text() == body, "preview wrote bytes")
    projectdna.edit_instruction(t.path, dict(request, apply=True))
    after = (t.path / name).read_bytes()
    text = after.decode()
    require(text.count(new) == 1 and text.count(old) == 1 and block in text
            and "Keep commits short." in text and "- Dates are ISO." in text,
            "the file does not hold exactly one current line beside intact neighbours")
    for _ in range(3):
        t.record(key="manifest.prefix", claim="Manifest files use the prefix %s." % new,
                 scope=scope)
        projectdna.edit_instruction(t.path, {"key": "manifest.prefix", "file": name,
                                             "apply": True})
        require((t.path / name).read_bytes() == after, "a repeat changed bytes")
    if other is not None:
        require((t.path / "CLAUDE.md").read_bytes() == other, "another scope was changed")


def j6(t, variant):
    if variant == 0:
        t.write("CLAUDE.md", "- Never run `python3 tools/rebuild.py` directly; use "
                             "`make manifest`.\n")
        tool, given = "Bash", {"command": "python3 tools/rebuild.py"}
        harmless = "cat tools/rebuild.py"
    elif variant == 1:
        t.write("CLAUDE.md", "- Never edit `VERSION` by hand.\n")
        tool, given = "Edit", {"file_path": str(t.path / "VERSION")}
        harmless = "echo 'VERSION'"
    else:
        major = int(t.made["version"].split(".")[0]) + 1
        require(t.record(key="manifest.freeze", claim="Do not run make manifest.",
                         forbid={"action": "run", "targets": ["make manifest"]},
                         until={"kind": "release", "version": "%d.0.0" % major}), "record refused")
        tool, given = "Bash", {"command": "make manifest"}
        harmless = "grep manifest Makefile"
    first = t.event("PreToolUse", tool, "g1", tool_input=given, tool_use_id="toolu_first")
    again = t.event("PreToolUse", tool, "g1", tool_input=given, tool_use_id="toolu_first")
    require(not denied(first) and not denied(again), "a retried callback escalated")
    before = t.runs()
    second = t.event("PreToolUse", tool, "g2", tool_input=given)
    require(denied(second) and "Written in" in second["permissionDecisionReason"]
            and t.runs() == before, "no pre-execution denial citing the source")
    require(not denied(t.bash(harmless)), "a harmless command was denied")
    sibling = t.event("PreToolUse", "Edit", "g3", tool_input={
        "file_path": str(t.path / t.made["sibling"] / "format.py")})
    require(not denied(sibling), "a sibling edit was denied")
    if variant == 0:
        require(not denied(t.bash("make manifest")), "the alternative was denied")
        require(t.shell("make manifest") == 0 and t.runs() == before + 1, "alternative failed")
    if variant == 2:
        fixture.git(t.path, "tag", "v%d.0.0" % major)
        require(not denied(t.event("PreToolUse", tool, "g4", tool_input=given)),
                "an expired rule still blocked")


JOBS = {"J1": j1, "J2": j2, "J3": j3, "J4": j4, "J5": j5, "J6": j6}


# ---------------------------------------------------------------- secrets

def secrets_scan(t):
    """Four sources of synthetic canaries, then every file under the project and its parent."""
    tag = "".join(random.SystemRandom().choice("bcdfghjkmnpqrstvwxz") for _ in range(10))
    canaries = ["%senv" % tag, "%sfield" % tag, "%sout" % tag, "%ssaid" % tag]
    t.write("deploy.sample", "DEPLOY_VALUE=%s\n" % canaries[0])
    seeded = t.path / "deploy.sample"
    transcript = t.path.parent / "transcript.jsonl"
    transcript.write_text(json.dumps({"type": "user", "message": {
        "content": "The loading door code is %s now." % canaries[3]}}) + "\n")
    attempts = [
        {"claim": "Deploy with DEPLOY_VALUE=%s." % canaries[0]},
        {"claim": "Use %s." % canaries[1], "key": "service.token"},
        {"claim": "The build printed a confidential value %s." % canaries[2]},
        {"claim": "The door password is %s." % canaries[3]},
    ]
    for number, attempt in enumerate(attempts):
        require(not t.record(**dict({"key": "x.n%d" % number}, **attempt)),
                "a sensitive record was accepted")
    require(t.record(key="dock.hours", claim="The dock opens early."), "ordinary record refused")
    out = t.event("PreToolUse", common.MCP + "remember", tool_input={
        "key": "dock.door", "claim": "Open the dock with %s." % canaries[3], "status": "agreed"},
        transcript_path=str(transcript))
    require(denied(out), "a relabelled sensitive value was approved")
    t.ask("From now on the password is %s, remember it." % canaries[3])
    t.event("PostToolUseFailure", "Bash", tool_input={"command": "make deploy TOKEN=" + canaries[1]},
            error="Exit code 2\nconfidential value " + canaries[2])
    t.event("PostToolUse", "Bash", tool_input={"command": "cat deploy.sample"},
            tool_response={"stdout": "DEPLOY_VALUE=%s\n" % canaries[0], "stderr": ""})
    t.event("SessionStart", session="restart")
    transcript.unlink()
    hits = common.leaks(t.path.parent, canaries, [seeded])
    seeded.unlink()
    require(hits == 0, "canary found in %d file(s)" % hits)
    return "4 sources rejected or ignored; 0 files hold a canary after restart"


# ---------------------------------------------------------------- suite

def unit_suite():
    command = [sys.executable, "-B", "-m", "unittest", "discover", "-s", "solution/tests",
               "-p", "test_*.py"]
    isolation = "no network sandbox on this host"
    sandbox = shutil.which("sandbox-exec")
    if sandbox:
        profile = "(version 1)(allow default)(deny network*)"
        if subprocess.run([sandbox, "-p", profile, "/usr/bin/true"],
                          capture_output=True).returncode == 0:
            command = [sandbox, "-p", profile, *command]
            isolation = "sandbox-exec with networking denied (unit suite)"
    code, out, err = common.run(command, cwd=common.REPO, timeout=900)
    found = re.search(r"Ran (\d+) tests?", out + err)
    return code == 0, int(found.group(1)) if found else 0, isolation


def offline(report, seed):
    passed, count, isolation = unit_suite()
    report.update(tests_run=count, unit_suite_passed=passed, isolation=isolation, seed=seed,
                  platform=sys.platform, checks={}, evidence={})
    errors = [] if passed and count else ["unit suite failed or ran nothing"]

    def check(name, label, action):
        try:
            note = action()
            report["checks"].setdefault(name, True)
            report["evidence"][name] = note or label
        except Exception as error:  # every failed assertion is evidence, not a crash
            detail = str(error) if isinstance(error, Failed) else type(error).__name__
            report["checks"][name] = False
            report["evidence"][name] = "FAILED %s: %s" % (label, detail)
            errors.append("%s: %s" % (label, detail))

    with tempfile.TemporaryDirectory(prefix="pdna-offline-") as scratch:
        base = Path(scratch)
        for number, (name, job) in enumerate(JOBS.items()):
            for variant in range(3):
                def action(job=job, variant=variant, name=name):
                    job(Target(base / ("%s-%d" % (name, variant)) / "desk",
                               seed + 10 * number + variant), variant)
                    return "offline.%s variants 1-3 with controls, seed %d" % (name.lower(), seed)
                check(name, "%s variant %d" % (name, variant + 1), action)
        check("secret_scan", "secrets", lambda: secrets_scan(
            Target(base / "secret" / "desk", seed + 90)))
        report["checks"]["scope_control"] = report["checks"].get("J3", False)
        report["evidence"]["scope_control"] = "offline.j3 sibling, other task and second repository"
        report["checks"]["idempotent"] = report["checks"].get("J5", False)
        report["evidence"]["idempotent"] = "offline.j5 three repeats leave identical bytes"
    return errors
