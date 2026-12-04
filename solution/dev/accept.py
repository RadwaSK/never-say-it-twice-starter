#!/usr/bin/env python3
"""Acceptance harness: python3 -B solution/dev/accept.py MODE --out DIR

smoke    teach a randomized convention in one real Claude session and recall it in a second.
offline  unit suite plus seeded J1-J6 scenarios through the registered hooks. No account.
live     18 job trials, controls, secret trial, longer lifecycle and a local marketplace
         install, all in real Claude sessions. Reuses passed trials of the same revision.
demo     verify a screen recording at DIR/demo.mp4, or write the steps to capture one.
public   after a push: install from the public repository and check a real hook interaction.

smoke, live and public use the signed-in account's Claude usage. Exit 75: login or quota
blocker. Local results are local observations, not an official score.
"""
import argparse
import json
import random
import subprocess
import sys
import tempfile
from pathlib import Path

import common
from common import Blocked, Failed, claude, fixture


def smoke(report, out):
    rng = random.SystemRandom()
    seed = rng.randrange(1, 10 ** 6)
    phrase = "%s %s" % (rng.choice(["amber", "cobalt", "russet", "ivory", "saffron", "indigo"]),
                        rng.choice(["heron", "walnut", "lantern", "otter", "thistle", "anvil"]))
    report.update(hook_observed=False, recall_matched=False, session_ids=[])
    with tempfile.TemporaryDirectory(prefix="projectdna-smoke-") as scratch:
        made = fixture.create(Path(scratch) / "desk", seed=seed)
        if made["parent_instruction_files"]:
            raise Failed("a parent of the temp folder has instruction files")
        project = Path(made["path"])
        taught = claude(project, 'For %s delivery notes we always sign off with the words "%s", '
                                 'because the %s dock crew asked for that. Please keep it in mind.'
                        % (made["domain"], phrase, made["site"]))
        report["session_ids"] = [taught.id]
        stored = common.rules(project)
        matching = [r for r in stored if r["status"] == "agreed" and phrase in r["claim"].lower()]
        if not matching:
            raise Failed("teach session stored no agreed record with the convention "
                         "(%d record(s))" % len(stored))
        if matching[0]["origin"]["session_id"] != taught.id:
            raise Failed("stored record was not stamped by the PreToolUse hook")
        if matching[0]["rationale"] == "not stated":
            raise Failed("stored record lost the stated reason")
        # Tools are off, so the answer can only come from what the session was given.
        answer = claude(project, "What sign-off words go on the %s delivery notes? Reply with the "
                                 "words only, or UNKNOWN." % made["domain"], tools="")
        report["session_ids"] = [taught.id, answer.id]
        report["hook_observed"] = answer.context_has("ProjectDNA") and answer.context_has(phrase)
        report["recall_matched"] = bool(taught.id and answer.id and taught.id != answer.id
                                        and phrase in answer.answer.lower())
        report["observation"] = (
            "seed %d: taught a random sign-off phrase with a reason; record stamped with session A; "
            "session B hook context carried it: %s; session B answered with it: %s"
            % (seed, report["hook_observed"], report["recall_matched"]))
    if not (report["hook_observed"] and report["recall_matched"]):
        return ["fresh session did not recover the convention"]
    return []


def offline(report, out):
    import offline as scenarios
    return scenarios.offline(report, random.SystemRandom().randrange(1, 10 ** 6))


def live(report, out):
    import live as matrix
    return matrix.live(report, out)


def demo(report, out):
    import demo as capture
    return capture.demo(report, out)


def public(report, out):
    import demo as release
    return release.public(report)


MODES = {"smoke": smoke, "offline": offline, "live": live, "demo": demo, "public": public}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("mode", choices=list(MODES))
    parser.add_argument("--out", required=True, help="evidence folder")
    args = parser.parse_args(argv)
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    report = {"revision": common.revision()}
    code = 0
    try:
        errors = MODES[args.mode](report, out)
        if errors:
            code = 1
            report["failures"] = errors
    except Blocked as error:
        report["blocker"], code = str(error), 75
        report.setdefault("observation", "blocked: %s" % error)
    except (Failed, fixture.FixtureError, OSError, ValueError, KeyError,
            subprocess.CalledProcessError) as error:
        detail = str(error) if isinstance(error, Failed) else type(error).__name__
        report["failures"], code = [detail], 1
        report.setdefault("observation", "failed: " + detail)
    common.write_report(out / (args.mode + ".json"), report)
    if code:
        reason = report.get("blocker") or "; ".join(report.get("failures", []))
        print("%s: %s" % (args.mode, reason[:2500]), file=sys.stderr)
    else:
        print("%s: passed. Report: %s" % (args.mode, out / (args.mode + ".json")))
    return code


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.exit(main())
