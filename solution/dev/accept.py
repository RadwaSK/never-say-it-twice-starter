#!/usr/bin/env python3
"""Acceptance harness: python3 -B solution/dev/accept.py MODE --out DIR

smoke  teach a randomized convention in one real Claude session and recall it in a
       second, through ./try-plugin in a new practice project outside this repo.
       Uses the signed-in account's Claude usage. Exit 75: login or quota blocker.
"""
import argparse
import hashlib
import json
import os
import random
import re
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "solution" / "dev"))
import fixture  # noqa: E402

BLOCKED = re.compile(r"rate[_ -]?limit|usage limit|hit your .*limit|out of (?:usage|credits)|"
                     r"authentication[_ -]?(?:failed|error)|not logged in|credit balance is too low|"
                     r"insufficient[_ -]quota|invalid (?:api key|oauth token)", re.I)
DROP_ENV = ("PROJECTDNA_", "CLAUDE_PLUGIN", "CLAUDE_PROJECT", "CLAUDE_CODE_PLUGIN",
            "CLAUDE_CODE_SESSION", "CLAUDE_CODE_ENTRYPOINT", "CLAUDECODE", "CLAUDE_ENV_FILE")


class Blocked(Exception):
    pass


class Failed(Exception):
    pass


def revision():
    given = os.environ.get("PROJECTDNA_REVISION")
    if given:
        return given
    parts = [fixture.git(REPO, "rev-parse", "HEAD:" + p)
             for p in ("solution", ".claude-plugin", "try-plugin", "check")]
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:24]


def write_report(path, data):
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)


def session(project, prompt, *options):
    """One fresh CLI session. Events stay in memory and are never written."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(DROP_ENV)}
    command = [str(REPO / "try-plugin"), str(project), "-p", prompt, "--output-format",
               "stream-json", "--verbose", "--include-hook-events", "--max-turns", "10", *options]
    with subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True, errors="replace",
                          start_new_session=True) as process:
        try:
            out, err = process.communicate(timeout=300)
        except BaseException as error:
            os.killpg(process.pid, signal.SIGKILL)
            process.communicate()
            if isinstance(error, subprocess.TimeoutExpired):
                raise Failed("a Claude session exceeded 300 seconds")
            raise
    events = []
    for line in out.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue  # try-plugin's own banner
        if isinstance(event, dict):
            events.append(event)
    result = next((e for e in reversed(events) if e.get("type") == "result"), {})
    if process.returncode or result.get("is_error") or result.get("subtype") != "success":
        if BLOCKED.search(err + str(result.get("result", "")) + str(result.get("error", ""))):
            raise Blocked("Claude login or usage limit")
        raise Failed("Claude session failed (exit %d, %s)"
                     % (process.returncode, result.get("subtype", "no result")))
    return result, events


def smoke(report):
    rng = random.SystemRandom()
    seed = rng.randrange(1, 10 ** 6)
    phrase = "%s %s" % (rng.choice(["amber", "cobalt", "russet", "ivory", "saffron", "indigo"]),
                        rng.choice(["heron", "walnut", "lantern", "otter", "thistle", "anvil"]))
    with tempfile.TemporaryDirectory(prefix="projectdna-smoke-") as scratch:
        made = fixture.create(Path(scratch) / "desk", seed=seed)
        if made["parent_instruction_files"]:
            raise Failed("a parent of the temp folder has instruction files")
        project = Path(made["path"])
        taught, _ = session(
            project, 'For %s delivery notes we always sign off with the words "%s", because the '
                     '%s dock crew asked for that. Please keep it in mind.'
                     % (made["domain"], phrase, made["site"]))
        first = taught.get("session_id", "")
        report["session_ids"] = [first]
        store = project / ".projectdna" / "memory.json"
        rules = json.loads(store.read_text())["rules"] if store.is_file() else []
        matching = [r for r in rules if r["status"] == "agreed" and phrase in r["claim"].lower()]
        if not matching:
            raise Failed("teach session stored no agreed record with the convention "
                         "(%d record(s))" % len(rules))
        if matching[0]["origin"]["session_id"] != first:
            raise Failed("stored record was not stamped by the PreToolUse hook")
        if matching[0]["rationale"] == "not stated":
            raise Failed("stored record lost the stated reason")

        # Tools are off, so the answer can only come from what the session was given.
        answer, events = session(
            project, "What sign-off words go on the %s delivery notes? Reply with the words only, "
                     "or UNKNOWN." % made["domain"], "--tools", "")
        second = answer.get("session_id", "")
        report["session_ids"] = [first, second]
        report["hook_observed"] = any(
            e.get("type") == "system" and str(e.get("subtype", "")).startswith("hook")
            and "ProjectDNA" in json.dumps(e) and phrase in json.dumps(e).lower() for e in events)
        report["recall_matched"] = bool(
            first and second and first != second
            and phrase in str(answer.get("result", "")).lower())
        report["observation"] = (
            "seed %d: taught a random sign-off phrase with a reason; record stamped with session A; "
            "session B hook context carried it: %s; session B answered with it: %s"
            % (seed, report["hook_observed"], report["recall_matched"]))
    if not (report["hook_observed"] and report["recall_matched"]):
        raise Failed("fresh session did not recover the convention")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("mode", choices=["smoke"])
    parser.add_argument("--out", required=True, help="evidence folder")
    args = parser.parse_args(argv)
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    report = {"revision": revision(), "hook_observed": False, "recall_matched": False,
              "session_ids": [], "observation": ""}
    code = 0
    try:
        smoke(report)
    except Blocked as error:
        report["observation"], code = "blocked: %s" % error, 75
    except (Failed, fixture.FixtureError, OSError, ValueError, KeyError,
            subprocess.CalledProcessError) as error:
        detail = str(error) if isinstance(error, Failed) else type(error).__name__
        report["observation"], code = "failed: " + detail, 1
    write_report(out / (args.mode + ".json"), report)
    print("%s: %s" % (args.mode, report["observation"]), file=sys.stderr if code else sys.stdout)
    return code


if __name__ == "__main__":
    sys.exit(main())
