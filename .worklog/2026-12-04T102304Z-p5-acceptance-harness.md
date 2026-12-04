# P5: acceptance harness and repairs

## Their words

This message is the automated phase prompt sent by the local launcher:

> Execute only P5 in projectdna-plan/02-PHASES.md, end to end. Read root CLAUDE.md, projectdna-plan/01-BRIEF.md and the applicable evaluation/release instructions. Use the existing checkout and your normal Claude Code tools. Work autonomously. The top-level launcher handles live trials, capture, and publication checks after your commit. Implement all interfaces assigned in this phase. Inspect the available sanitized receipts. Update private progress.md in PROJECTDNA_STATE, write the genuine organizer work-log entry for this actual conversation and commit it with or after the phase changes before replying. Keep the planning pack local. No external publication in this build session.

## What I did

- I wrote the acceptance harness in solution/dev/ with the modes offline, live, demo and public, and moved smoke onto the same shared code.
- Running the offline scenarios, I found that a missing shell script was classed as "not supported on this machine", so its repeat was not stopped. I fixed it and added a test.
- Reading the intake code, I saw that a value called sensitive in the conversation could be stored if the written field left the label out. I added a check at the write hook and tests.
- From a clean clone of the commit: manifest validation passed, 83 tests passed, offline acceptance passed. ./check has 1 FAIL (README, a P6 item).
- I installed the plugin from the local marketplace at local scope in a temporary project and removed it again. No session ran with it.
- I did not run any live Claude trial. I checked the live harness only against a fake claude command, which says nothing about real behavior. I did not run the demo walkthrough or the public check. Nothing was pushed.
- One command of mine tried to print an earlier work-log entry along with other files. The permission check denied the whole command, so nothing was read. The repo rules say not to open earlier entries, and I did not try again.
- I used no helper agent.

## Files changed

- solution/dev/accept.py, common.py, offline.py, live.py, demo.py
- solution/scripts/labelled.py, projectdna.py, recovery.py
- solution/tests/test_laundered.py, test_recovery.py
- this entry

## Where it stands

The P5 build work and offline gate are done. P5 is not finished: the live receipts are for the launcher to produce, and they have not been run.
