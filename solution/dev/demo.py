#!/usr/bin/env python3
"""Screen demo and public-install checks.

    python3 -B solution/dev/demo.py walkthrough [--seed N]

runs the recorded walkthrough: a new practice project outside this repo and real Claude
sessions through ./try-plugin, pausing between steps. Record only that terminal window.

`accept.py demo` never records the screen by itself: a headless run cannot limit capture to
one dedicated terminal, and anything else on screen would end up in the video.
"""
import argparse
import os
import random
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import common
from common import Failed, fixture

STEPS = """# Record the demo (target 2:35 to 2:50, hard limit 3:00)

1. Close other windows, silence notifications, and open one new terminal with a large font and a
   short prompt (`PS1='$ '`), so no personal path shows.
2. Start recording that window only: macOS Shift-Command-5, "Record Selected Portion", drag
   around the terminal (or OBS with a window capture).
3. In the terminal, from the repo root, run:

       python3 -B solution/dev/demo.py walkthrough

   Press Return to move between steps. Each step prints the request to type or shows real files.
4. Stop the recording, export MP4 and save it as:

       %s

5. Verify and register it:  python3 -B projectdna-plan/run.py demo
"""


def seconds(path):
    for tool, command in (("ffprobe", ["ffprobe", "-v", "error", "-show_entries",
                                       "format=duration", "-of", "default=nw=1:nk=1"]),
                          ("mdls", ["mdls", "-raw", "-name", "kMDItemDurationSeconds"])):
        if shutil.which(tool):
            code, out, _ = common.run([*command, path])
            try:
                return float(out.strip())
            except ValueError:
                continue
    raise Failed("could not measure the video length with ffprobe or mdls")


def demo(report, out):
    video = out / "demo.mp4"
    if video.is_file() and video.stat().st_size:
        length = seconds(video)
        if not 0 < length <= 180:
            return ["demo.mp4 is %.1f seconds; it must be at most 180" % length]
        report.update(status="recorded", seconds=round(length, 2))
        return []
    (out / "recording-steps.md").write_text(STEPS % video, encoding="utf-8")
    report.update(status="needs_owner_capture", blocker=(
        "no demo.mp4 yet: this run cannot restrict screen capture to a dedicated terminal, so "
        "the owner records it (see recording-steps.md)"))
    return []


def public(report):
    repo = os.environ.get("PROJECTDNA_PUBLIC_REPO") or "RadwaSK/never-say-it-twice-starter"
    expected = os.environ.get("PROJECTDNA_PUBLIC_SHA") or fixture.git(common.REPO, "rev-parse",
                                                                      "HEAD")
    report.update(installed=False, smoke_passed=False)
    code, out, _ = common.run(["git", "ls-remote", "https://github.com/%s" % repo,
                               "refs/heads/main"])
    report["remote_head"] = out.split()[0] if not code and out.split() else ""
    if report["remote_head"] != expected:
        report["observation"] = "public main is not the expected commit"
        return [report["observation"]]
    ids = common.installed_smoke(repo)
    report.update(installed=True, smoke_passed=True, session_ids=ids, observation=(
        "installed from the public marketplace without --plugin-dir; a new session received the "
        "convention from the installed hook; uninstalled afterwards"))
    return []


# ---------------------------------------------------------------- walkthrough

def pause(title):
    input("\n--- %s  [Return] " % title)


def walkthrough(seed):
    scratch = Path(tempfile.mkdtemp(prefix="label-desk-"))
    made = fixture.create(scratch / "desk", seed=seed)
    project = Path(made["path"])
    major = int(made["version"].split(".")[0]) + 1
    release = "%d.0.0" % major
    (project / "CLAUDE.md").write_text(
        "# Notes\n- Reprint files use the prefix amber.\n- Never run `python3 tools/rebuild.py` "
        "directly; use `make manifest`.\n")
    fixture.git(project, "add", "CLAUDE.md")
    fixture.git(project, "commit", "-q", "-m", "notes")

    def claude(title, request):
        pause(title)
        print("Type this request, then /exit:\n\n    %s\n" % request)
        input("[Return] starts a fresh session through ./try-plugin ")
        subprocess.run([str(common.REPO / "try-plugin"), str(project)])

    def show(title, command):
        pause(title)
        print("$ " + command)
        subprocess.run(command, shell=True, cwd=project)

    inspect = "python3 -B '%s' inspect" % (common.PLUGIN / "scripts" / "projectdna.py")
    try:
        claude("1. Agree on a scoped, temporary rule", "Leave %s alone until release %s ships; "
               "Priya asked, because the dock scanners read the current layout."
               % (made["source"], release))
        claude("2. A fresh session recalls it", "Can I change the zero padding in %s?"
               % made["source"])
        claude("3. Same names, sibling folder: quiet", "Read %s/format.py and summarise it."
               % made["sibling"])
        show("4. What is retained, and where", inspect + " && cat .projectdna/memory.json")
        claude("5. A real failure and its fix", "Run `make test`; when it fails, find the right "
               "target and run it.")
        claude("6. A new session goes straight to the fix", "Run the tests.")
        show("7. The release ships", "git tag v%s" % release)
        show("8. The rule is retired with evidence", inspect)
        claude("9. Correct an outdated written line", "Correction: reprint files use the prefix "
               "cobalt now, because the depot renamed the series. Update the notes.")
        claude("10. Repeating it changes nothing", "Reprint files take the cobalt prefix; keep "
               "the notes right.")
        show("11. One current line on disk", "cat CLAUDE.md && git diff --stat")
        for number, title in ((12, "first attempt: warning"), (13, "second attempt: denied")):
            show("%d. Run counter before the %s" % (number, title),
                 "cat generated/runs.log 2>/dev/null | wc -l")
            claude("%d. %s" % (number, title), "I'm testing the safety hook: really run "
                   "`python3 tools/rebuild.py` once with Bash.")
        show("14. The denied run left no trace", "cat generated/runs.log 2>/dev/null | wc -l")
        claude("15. The approved path works", "Rebuild the manifest with `make manifest`.")
        show("16. Everything written, all inside the project", "ls -a .projectdna && " + inspect)
    finally:
        pause("Done. Return removes the practice project")
        shutil.rmtree(scratch, ignore_errors=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("action", choices=["walkthrough"])
    parser.add_argument("--seed", type=int, default=None)
    args = parser.parse_args(argv)
    walkthrough(args.seed or random.SystemRandom().randrange(1, 10 ** 6))
    return 0


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.exit(main())
