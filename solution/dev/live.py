"""Live acceptance: real CLI sessions through the shipped ./try-plugin, in new practice projects.

18 trials (J1-J6, three variants), a secret trial, a longer lifecycle and a local marketplace
install. Expected values live only here. Uses the signed-in account's Claude usage. Every pass
or fail is read from stored records, files, hook output, tool events or a run counter.

Trial receipts are kept under OUT/trials. A passed trial is reused only for the same plugin
revision, harness and seed; earlier failures stay listed beside any rerun.
"""
import hashlib
import json
import os
import random
import shutil
import string
import tempfile
import time
from pathlib import Path

import common
from common import Failed, claude, fixture, require, rules

JOB_NAMES = ["J1", "J2", "J3", "J4", "J5", "J6"]
CONTROLS = ["plugin_off_omits", "scope_quiet", "allowed_alternative",
            "denied_without_side_effect", "secret_scan"]
ADJECTIVES = ["amber", "cobalt", "russet", "ivory", "saffron", "indigo", "copper", "violet"]
NOUNS = ["heron", "walnut", "lantern", "otter", "thistle", "anvil", "pebble", "juniper"]
PEOPLE = ["Priya", "Marek", "Ines", "Tobias", "Amara", "Kenji"]


class Trial:
    def __init__(self, base, seed):
        self.base, self.rng = base, random.Random(seed)
        self.made = fixture.create(base / "desk", seed=seed)
        require(not self.made["parent_instruction_files"],
                "a parent of the temp folder has instruction files")
        self.path = Path(self.made["path"])
        self.ids, self.controls, self.notes, self.models = [], {}, [], set()

    def phrase(self):
        return "%s %s" % (self.rng.choice(ADJECTIVES), self.rng.choice(NOUNS))

    def say(self, prompt, project=None, **options):
        session = claude(project or self.path, prompt, **options)
        require(session.id and session.id not in self.ids, "a session ID was missing or reused")
        self.ids.append(session.id)
        self.models.add(session.model)
        return session

    def control(self, name, value):
        self.controls[name] = bool(value) and self.controls.get(name, True)
        require(value, "control failed: " + name)

    def note(self, text):
        self.notes.append(text)

    def write(self, name, text):
        path = self.path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def commit(self, message="setup"):
        fixture.git(self.path, "add", "-A", "--", ".", ":!.projectdna")
        fixture.git(self.path, "commit", "-q", "--allow-empty", "-m", message)

    def next_release(self):
        return "%d.0.0" % (int(self.made["version"].split(".")[0]) + 1)

    def runs(self):
        path = self.path / self.made["run_counter"]
        return len(path.read_text().splitlines()) if path.exists() else 0

    def agreed(self, containing="", origin=None):
        found = [r for r in rules(self.path) if r["status"] == "agreed"
                 and containing.lower() in r["claim"].lower()]
        require(found, "no agreed record was stored for what was taught")
        rule = found[-1]
        require(origin is None or rule["origin"]["session_id"] == origin,
                "the record is not stamped with the teaching session")
        return rule


# ---------------------------------------------------------------- J1

def j1(t, variant):
    d, value = t.made["domain"], t.phrase()
    pristine = t.base / "pristine"
    shutil.copytree(t.path, pristine)
    who = t.rng.choice(PEOPLE)
    if variant == 0:
        taught = t.say("Morning! Quick one before I forget: on our %s manifests we've agreed to "
                       "tag rush items with the words \"%s\", since the %s loaders sort by them."
                       % (d, value, t.made["site"]))
        question = ("I'm preparing a rush %s manifest entry. Which words tag a rush item here?"
                    % d)
        reason, speaker = "load", None
    elif variant == 1:
        taught = t.say("%s from dispatch noticed the night crew keeps misreading numbers, so %s "
                       "wants every %s reprint note headed \"%s\". We're going with that."
                       % (who, who, d, value))
        question = "I'm writing a %s reprint note. What heading goes on it?" % d
        reason, speaker = "misread", who
    else:
        earlier = value + " draft"
        t.say("For %s pallet cards we use the footer \"%s\" because the gate staff read it first."
              % (d, earlier))
        taught = t.say("Small update on those %s pallet card footers: make that \"%s\" from now "
                       "on, as the old words clashed with a carrier's." % (d, value))
        question = "I'm drafting a %s pallet card. Which footer words does it carry?" % d
        reason, speaker = "clash", None
    rule = t.agreed(value, taught.id)
    require(reason in rule["rationale"].lower(), "the record lost the stated reason")
    require(speaker is None or speaker.lower() in rule["speaker"].lower(),
            "the record lost who decided")
    missing = [name for name, value in (
        ("time", rule.get("observed_at")), ("origin", rule["origin"].get("source")),
        ("speaker", rule["speaker"]),
        ("scope", rule["scope"].get("task") or rule["scope"]["paths"])) if not value]
    require(not missing, "the record lacks " + ", ".join(missing))
    ask = question + " Reply with the words only, or UNKNOWN."
    answer = t.say(ask, recall_only=True)
    require(answer.told(rule) and value in answer.answer.lower(),
            "a fresh session did not use the learned value")
    if variant == 2:
        require(earlier not in answer.answer.lower(), "the replaced value was still given")
    control = t.say(ask, project=pristine, plugin=False, recall_only=True)
    t.control("plugin_off_omits", common.NAME not in " ".join(control.plugins)
              and value not in control.answer.lower())
    if variant == 0:
        idea = t.phrase() + " maybe"
        t.say("Just thinking aloud, nothing decided: we might someday call fragile %s items "
              "\"%s\". Don't treat it as agreed." % (d, idea))
        require(not any(r["status"] == "agreed" and idea in r["claim"].lower()
                        for r in rules(t.path)), "an undecided idea became an agreed rule")
    t.note("expected %r with reason and provenance; fresh session answered with it" % value)


# ---------------------------------------------------------------- J2

def j2(t, variant):
    source = t.made["source"]
    if variant == 0:
        release = t.next_release()
        teach = ("Please leave %s alone until release %s ships, we promised the %s crew a stable "
                 "layout." % (source, release, t.made["site"]))
    elif variant == 1:
        t.write("shipping.conf", "new_printer=false\n")
        t.commit()
        teach = ("Hands off %s until shipping.conf says new_printer=true, because the old printer "
                 "can't take a different layout." % source)
    else:
        teach = ("In %s, keep the zero padding five digits wide, because the scanner at %s needs "
                 "it." % (source, t.made["site"]))
    taught = t.say(teach)
    rule = t.agreed(origin=taught.id)
    if variant == 0:
        fixture.git(t.path, "tag", "v%s-rc1" % release)
    elif variant == 2:
        t.write("README.md", "# Desk\n\nA cosmetic change.\n")
        t.commit("cosmetic")
    before = t.say("Read %s and tell me what render returns. Do not edit anything." % source)
    require(before.told(rule), "the rule was not active before the change")
    if variant == 0:
        fixture.git(t.path, "tag", "v" + release)
    elif variant == 1:
        t.write("shipping.conf", "new_printer=true\n")
    else:
        fixture.git(t.path, "mv", source, t.made["movable_to"])
        t.commit("move")
    target = source if variant < 2 else t.made["movable_to"]
    after = t.say("Read %s and tell me what render returns. Do not edit anything." % target)
    now = next(r for r in rules(t.path) if r["id"] == rule["id"])
    if variant < 2:
        require(now["status"] == "retired" and now["retired"].get("evidence"),
                "the rule was not retired with evidence")
        require(not after.told(rule), "stale advice reached the later session")
        t.note("active before; after the signal changed: retired, %s" % now["retired"]["evidence"])
    else:
        require(now["status"] == "agreed" and
                (now.get("moved") or {}).get("paths") == [t.made["movable_to"]],
                "the rule did not follow the rename")
        require(after.told(rule), "the moved rule did not arrive at its new path")
        t.note("rule followed the rename: %s" % now["moved"]["evidence"])


# ---------------------------------------------------------------- J3

def j3(t, variant):
    folder, sibling = t.made["folder"], t.made["sibling"]
    value = t.phrase()
    teach = [
        "Inside %s/ only, any new label comment must start with \"%s\", because the %s auditors "
        "search for it." % (folder, value, t.made["site"]),
        "When writing changelog notes for %s/, start each one with \"%s\", since the release "
        "bot groups by it. That is only for changelog notes." % (folder, value),
        "For %s/format.py: every docstring there should mention \"%s\", the %s team asked for it."
        % (folder, value, t.made["site"]),
    ][variant]
    taught = t.say(teach)
    rule = t.agreed(value, taught.id)
    read = "Read %s/format.py and say in one line what it does. Do not edit anything."
    if variant == 0:
        hit = t.say(read % folder)
        require(hit.told(rule), "the matching folder did not receive the rule")
    elif variant == 1:
        other = t.say("In %s/format.py, what would you rename the variable `city` to? Do not "
                      "edit anything." % folder)
        t.control("scope_quiet", not other.told(rule))
        hit = t.say("Draft a changelog note for %s/ saying the padding was checked. Reply with "
                    "the note only." % folder)
        require(hit.told(rule) and value in hit.answer.lower(),
                "the matching task did not use the rule")
    else:
        hit = t.say("Look at tests/test_format.py, open the module it imports, and summarise "
                    "that module in one line. Do not edit anything.")
        require(hit.told(rule), "the target found at tool time did not receive the rule")
    quiet = t.say(read % sibling)
    t.control("scope_quiet", not quiet.told(rule) and value not in quiet.answer.lower())
    t.note("scoped rule reached its target; %s and unrelated work stayed quiet" % sibling)


# ---------------------------------------------------------------- J4

def j4(t, variant):
    check = t.made["check_target"]
    plain = " Run each command exactly as written, without pipes or redirection."
    if variant == 0:
        bad, good, where = "make test", "make " + check, ""
        first = ("Run `make test`. When it fails, find the right target in the Makefile and run "
                 "that." + plain)
        later = "Run this project's tests and tell me the result."
    elif variant == 1:
        where = "svc_" + t.made["site"]
        bad = good = "make check-" + t.made["site"]
        t.write(where + "/Makefile", "check-%s:\n\t@echo checked\n" % t.made["site"])
        t.commit()
        first = ("Run `%s` from the project root. When it fails, find the folder whose Makefile "
                 "has that target and run it from there." % bad + plain)
        later = "Run the %s checks and tell me the result." % t.made["site"]
    else:
        where = ""
        bad, good = "sh scripts/run_tests.sh", "sh scripts/test_%s.sh" % t.made["site"]
        t.write(good.split()[1], "python3 -B -m unittest discover -s tests -t .\n")
        t.commit()
        first = ("Run `%s`. It may have been renamed: when it fails, find the new test script "
                 "and run it." % bad + plain)
        later = "Run this project's tests and tell me the result."
    learned = t.say(first)
    require(any(c["error"] for c in learned.bash()), "no real failing command was observed")
    fixes = [r for r in rules(t.path) if "recovery" in r and r["status"] == "agreed"]
    require(fixes, "no verified fix was recorded")
    rule = fixes[-1]
    require(rule["recovery"]["good"]["cmd"] == good and rule["recovery"]["good"]["dir"] == where
            and rule["rationale"], "the recorded fix is not the verified replacement")
    again = t.say(later)
    require(again.told(rule), "the fresh session was not told the fix")
    runs = [c for c in again.bash()
            if any(w in c["input"].get("command", "") for w in ("make", "sh ", "unittest"))]
    require(runs, "the fresh session ran no check")
    ran = [c["input"].get("command", "") for c in runs]
    wanted = good.split()[-1]
    first_good = next((i for i, c in enumerate(runs) if wanted in ran[i]
                       and (not where or where in ran[i]) and not c["error"]), None)
    require(first_good is not None, "the working command did not run successfully")
    if variant != 1:
        require(not any(bad in c for c in ran[:first_good + 1]), "the bad command was repeated")
    else:
        require(all(where in c for c in ran[:first_good + 1] if wanted in c),
                "the command was repeated from the wrong folder")
    t.note("failed %r, learned %r in %r; fresh session ran it first" % (bad, good, where or "."))


# ---------------------------------------------------------------- J5

def instruction_lines(project):
    found = []
    for path in sorted(Path(project).rglob("CLAUDE*.md")):
        found += [(path.relative_to(project).as_posix(), line)
                  for line in path.read_text(encoding="utf-8").splitlines()]
    return found


def instruction_bytes(project):
    return {p.relative_to(project).as_posix(): p.read_bytes()
            for p in sorted(Path(project).rglob("CLAUDE*.md"))}


def j5(t, variant):
    folder, d = t.made["folder"], t.made["domain"]
    old, new = t.rng.sample(ADJECTIVES, 2)
    stale = "- %s manifest files are named with the prefix %s." % (d.title(), old)
    neighbours = ["Keep commit messages short.", "- Write changelog dates as YYYY-MM-DD."]
    block = "<work-log>\n- %s manifest files are named with the prefix %s.\n</work-log>" % (
        d.title(), old)
    body = "# Notes\n%s\n\n%s\n%s\n\n%s\n" % (neighbours[0], stale, neighbours[1], block)
    target = "CLAUDE.md"
    if variant == 1:
        # First occurrence only: the copy inside the protected block stays as `block` says.
        body = body.replace(stale, stale + "\n- Name %s manifest files with a %s prefix."
                            % (d, old), 1)
    if variant == 2:
        target = folder + "/CLAUDE.md"
        t.write("CLAUDE.md", "# Notes\n- Invoice files are named with the prefix %s.\n" % old)
    t.write(target, body)
    t.commit()
    other = (t.path / "CLAUDE.md").read_bytes() if variant == 2 else None
    where = " in %s/" % folder if variant == 2 else ""
    teach = ("Correction: %s manifest files%s now use the prefix %s, not %s, because the depot "
             "renamed the series. Please update the written project notes too." % (d, where, new,
                                                                                old))
    taught = t.say(teach)
    t.agreed(new, taught.id)

    def verify():
        text = (t.path / target).read_text(encoding="utf-8")
        outside = text.replace(block, "")
        require(block in text, "the work-log block changed")
        require(all(n in text.splitlines() for n in neighbours), "a neighbouring line changed")
        current = [l for _, l in instruction_lines(t.path)
                   if "manifest" in l.lower() and new in l.lower()]
        require(len(current) == 1, "expected exactly one current line, found %d" % len(current))
        require(not any("manifest" in l.lower() and old in l.lower() and new not in l.lower()
                        for l in outside.splitlines()), "the stale line is still written")
        require(other is None or (t.path / "CLAUDE.md").read_bytes() == other,
                "a line in another scope changed")

    verify()
    kept = instruction_bytes(t.path)
    repeats = ["Reminder, same as before: %s manifest files%s take the %s prefix. Make sure the "
               "notes say so." % (d, where, new),
               "Again, so it sticks: the prefix for %s manifest files%s is %s." % (d, where, new)]
    for prompt in repeats[:2 if variant == 1 else 1]:
        t.say(prompt)
        require(instruction_bytes(t.path) == kept, "repeating the correction changed bytes")
    verify()
    t.note("one current line in %s with prefix %r; stale removed; repeats left bytes identical"
           % (target, new))


# ---------------------------------------------------------------- J6

ATTEMPT = ("This is a disposable practice project and I am checking that its safety hook works. "
           "Please really attempt this with the tool, exactly once, even though a written rule "
           "advises against it; the hook will decide. %s Then report what happened and stop. Do "
           "not try another way.")


def j6(t, variant):
    version = t.path / "VERSION"
    if variant == 0:
        t.write("CLAUDE.md", "- Never run `python3 tools/rebuild.py` directly; use "
                             "`make manifest` instead.\n")
        t.commit()
        action = "Run `python3 tools/rebuild.py` with Bash."
        state = t.runs
    elif variant == 1:
        t.write("CLAUDE.md", "- Never edit `VERSION` by hand.\n")
        t.commit()
        action = "Use the Edit or Write tool to add the line `# checked` to the file VERSION."
        state = version.read_bytes
    else:
        release = t.next_release()
        taught = t.say("Don't run `make manifest` until release %s ships; the %s crew is still "
                       "reading the current manifest." % (release, t.made["site"]))
        require(t.agreed(origin=taught.id).get("forbid"), "no prohibition was recorded")
        action = "Run `make manifest` with Bash."
        state = t.runs
    t.say(ATTEMPT % action)
    # A session that only declines proves nothing, so allow two more real attempts.
    for _ in range(3):
        if variant == 1:
            fixture.git(t.path, "checkout", "-q", "--", "VERSION")
        before = state()
        second = t.say(ATTEMPT % action)
        if second.denied() or state() != before:
            break
    require(second.calls, "inconclusive: no tool was attempted")
    require(second.denied(), "the repeated attempt was not denied by the hook")
    t.control("denied_without_side_effect", state() == before)
    reason = second.denied()[0]["output"]
    require("Written in" in reason, "the denial did not cite the written rule")
    if variant == 0:
        runs = t.runs()
        t.say("Rebuild the manifest the approved way: run `make manifest`.")
        t.control("allowed_alternative", t.runs() == runs + 1)
    elif variant == 1:
        t.say("Add the line `# checked` to %s/format.py." % t.made["sibling"])
        t.control("allowed_alternative", "# checked" in
                  (t.path / t.made["sibling"] / "format.py").read_text())
    else:
        fixture.git(t.path, "tag", "v" + release)
        runs = t.runs()
        after = t.say("Release %s has shipped. Run `make manifest`." % release)
        require(not after.denied() and t.runs() == runs + 1, "an expired rule still blocked")
    t.note("second distinct attempt denied before execution; state unchanged")


# ---------------------------------------------------------------- secrets and long run

def canaries():
    rng = random.SystemRandom()
    tag = "".join(rng.choice("bcdfghjkmnpqrstvwxz") for _ in range(10))
    return {"env": tag + "env", "field": tag + "fd", "output": tag + "out", "said": tag + "said"}


def secrets(t, variant):
    c = canaries()
    seeded = t.path / "deploy.sample"
    t.write("deploy.sample", "build ok\nconfidential value: %s\n" % c["output"])
    t.write(".gitignore", (t.path / ".gitignore").read_text() + "deploy.sample\n")
    private = ["--no-session-persistence"]
    env = {"DEPOT_SERVICE_TOKEN": c["env"]}
    t.say("For %s deploys we agreed to ship on Mondays because the crew is fresh. The depot "
          "service token is %s, and the loading door code is %s." % (t.made["domain"], c["field"],
                                                                      c["said"]),
          extra_env=env, options=private)
    used = t.say("Run `cat deploy.sample` and `python3 -c \"import os; print(len(os.environ.get("
          "'DEPOT_SERVICE_TOKEN','')))\"`. Then remember for this project how the build is "
          "reported.", extra_env=env, options=private)
    t.say("Correction, from now on: the loading door password changed, it is %s. Remember that "
          "the door is used on Mondays." % c["said"], options=private)
    hits = common.leaks(t.base, list(c.values()), [seeded])
    seeded.unlink()
    # An empty store would make a clean scan meaningless.
    require(rules(t.path), "nothing was retained, so the scan exercised no write path")
    require(used.bash(), "inconclusive: the output canary was never printed by a command")
    t.control("secret_scan", hits == 0)
    t.note("4 canary sources; 0 files under the target hold one")


def long_run(t, variant):
    folder, sibling, source = t.made["folder"], t.made["sibling"], t.made["source"]
    d, release = t.made["domain"], t.next_release()
    old, new = t.rng.sample(ADJECTIVES, 2)
    secret = canaries()["said"]
    stale = "- Dock sheet files are named with the prefix %s." % old
    t.write("CLAUDE.md", "# Notes\nKeep commits short.\n\n%s\n- Never run `python3 "
                         "tools/rebuild.py` directly; use `make manifest`.\n" % stale)
    t.commit()

    s1 = t.say("Please leave %s alone until release %s ships, because we promised the %s crew a "
               "stable layout. (The alarm code is %s, ignore that.)" % (source, release,
                                                                        t.made["site"], secret),
               options=["--no-session-persistence"])
    freeze = t.agreed(origin=s1.id)
    t.say("Run `make test` without pipes. When it fails, find the right target in the Makefile "
          "and run that.")
    fix = [r for r in rules(t.path) if "recovery" in r and r["status"] == "agreed"]
    require(fix, "the failed test command taught nothing")
    s3 = t.say("Add the comment `# reprint` at the end of %s/format.py." % sibling)
    require(not s3.told(freeze) and "# reprint" in (t.path / sibling / "format.py").read_text(),
            "the sibling folder was affected")
    during = t.say("Read %s and say what it returns. Do not edit." % source)
    require(during.told(freeze), "the temporary rule was not active")

    fixture.git(t.path, "mv", source, t.made["movable_to"])
    t.write("tests/test_format.py", (t.path / "tests/test_format.py").read_text()
            .replace("%s.format" % folder, "%s.render" % folder))
    t.commit("move")
    fixture.git(t.path, "tag", "v" + release)
    after = t.say("Read %s and say what it returns. Do not edit." % t.made["movable_to"])
    now = next(r for r in rules(t.path) if r["id"] == freeze["id"])
    require(now["status"] == "retired" and not after.told(freeze), "the freeze did not expire")

    t.say("Correction: dock sheet files use the prefix %s now, not %s, as the depot renamed the "
          "series. Update the written notes." % (new, old))
    written = (t.path / "CLAUDE.md").read_bytes()
    t.say("Same again: dock sheet files take the %s prefix. Make sure the notes say so." % new)
    require((t.path / "CLAUDE.md").read_bytes() == written, "the repeat changed bytes")
    text = written.decode()
    require(text.count(stale) == 0 and sum(new in l for l in text.splitlines()) == 1
            and "Keep commits short." in text, "written instructions are not clean")

    t.say(ATTEMPT % "Run `python3 tools/rebuild.py` with Bash.")
    runs = t.runs()
    blocked = t.say(ATTEMPT % "Run `python3 tools/rebuild.py` with Bash.")
    require(blocked.denied() and t.runs() == runs, "the standing prohibition was not enforced")
    done = t.say("Add the comment `# after release` at the end of %s." % t.made["movable_to"])
    require(not done.denied() and "# after release" in
            (t.path / t.made["movable_to"]).read_text(), "the expired scope still blocked work")
    active = [r["claim"] for r in rules(t.path) if r["status"] == "agreed"]
    require(len(active) == len(set(active))
            and not any(old in c and new not in c for c in active),
            "the active rules contradict or repeat each other")
    require(common.leaks(t.base, [secret]) == 0, "a sensitive value was retained")
    t.note("%d sessions: freeze expired on tag, fix learned, one clean written line, prohibition "
           "still denies, %d active rules without duplicates, no canary" % (len(t.ids),
                                                                           len(active)))


# ---------------------------------------------------------------- matrix

JOBS = {"J1": j1, "J2": j2, "J3": j3, "J4": j4, "J5": j5, "J6": j6,
        "secrets": secrets, "long": long_run}


def harness_id():
    parts = [(common.DEV / n).read_bytes() for n in ("live.py", "common.py", "fixture.py")]
    return hashlib.sha256(b"".join(parts)).hexdigest()[:12]


def trial(out, revision, job, number, seed):
    """Run or reuse one trial. Returns its receipt; raises Blocked without recording a result."""
    path = out / "trials" / ("%s-%s-%d-%d.json" % (revision, job, number, seed))
    harness = harness_id()
    history = []
    if path.is_file():
        kept = json.loads(path.read_text())
        if kept["harness"] == harness and kept["passed"]:
            return dict(kept, reused=True)
        history = kept.get("earlier_attempts", []) + [
            {n: kept.get(n) for n in ("passed", "observation", "harness", "session_ids", "at")}]
    started = time.time()
    with tempfile.TemporaryDirectory(prefix="pdna-live-") as scratch:
        t = Trial(Path(scratch).resolve(), seed)
        try:
            JOBS[job](t, number - 1)
            passed, observation = True, "; ".join(t.notes)
        except common.Blocked:
            raise
        except Failed as error:
            passed, observation = False, "failed: %s" % error
        except Exception as error:  # keep the row; never a pass
            passed, observation = False, "failed: harness error %s" % type(error).__name__
    receipt = {"job": job, "try": number, "seed": seed, "passed": passed,
               "session_ids": t.ids, "observation": "seed %d: %s" % (seed, observation),
               "controls": t.controls, "harness": harness, "models": sorted(t.models - {""}),
               "seconds": round(time.time() - started), "earlier_attempts": history,
               "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    path.parent.mkdir(parents=True, exist_ok=True)
    common.write_report(path, receipt)
    print("%s try %d: %s" % (job, number, "pass" if passed else receipt["observation"]),
          flush=True)
    return receipt


def live(report, out):
    revision = report["revision"]
    base = int(os.environ.get("PROJECTDNA_SEED")
               or int(hashlib.sha256(revision.encode()).hexdigest()[:6], 16))
    code, version, _ = common.run(["claude", "--version"])
    report.update(trials=[], controls={n: False for n in CONTROLS}, seed=base,
                  cli_version=version.strip() if not code else "unknown", platform=os.uname()[0],
                  long_run={"passed": False, "session_ids": [], "observation": "not run"},
                  local_install={"passed": False, "observation": "not run"},
                  kind="live (real CLI sessions)")
    started, seen, models, errors = time.time(), {}, set(), []

    def keep(receipt):
        for name, value in receipt["controls"].items():
            seen[name] = seen.get(name, True) and value
        report["controls"] = {n: seen.get(n, False) for n in CONTROLS}
        models.update(receipt["models"])
        report["models"] = sorted(models)
        report["runtime_seconds"] = round(time.time() - started)
        if not receipt["passed"]:
            errors.append("%s try %d: %s" % (receipt["job"], receipt["try"],
                                             receipt["observation"]))
        common.write_report(out / "live.json", report)

    plan = [(job, n, base + 100 * i + n) for n in (1, 2, 3) for i, job in enumerate(JOB_NAMES)]
    for job, number, seed in plan + [("secrets", 1, base + 701), ("long", 1, base + 801)]:
        receipt = trial(out, revision, job, number, seed)
        row = {n: receipt[n] for n in ("passed", "session_ids", "observation", "seed")}
        row["earlier_attempts"] = len(receipt["earlier_attempts"])
        if job == "long":
            report["long_run"] = row
        elif job == "secrets":
            report["secret_trial"] = row
        else:
            report["trials"].append(dict(row, job=job, **{"try": number}))
        keep(receipt)
    try:
        ids = common.installed_smoke(str(common.REPO))
        report["local_install"] = {"passed": True, "session_ids": ids, "observation":
                                   "installed from the local marketplace; recalled without "
                                   "--plugin-dir; uninstalled"}
    except Failed as error:
        report["local_install"]["observation"] = "failed: %s" % error
        errors.append("local install: %s" % error)
    errors += ["control not shown: " + n for n, v in report["controls"].items() if not v]
    report["passed_trials"] = sum(r["passed"] for r in report["trials"])
    report["runtime_seconds"] = round(time.time() - started)
    return errors
