# P5 repair: decisions stored without saying where they apply

## Their words

(An automated phase prompt with the launcher's failure output.)

> Execute only P5 in projectdna-plan/02-PHASES.md, end to end. Read root CLAUDE.md, projectdna-plan/01-BRIEF.md and the applicable evaluation/release instructions. Use the existing checkout and your normal Claude Code tools. Work autonomously. The top-level launcher handles live trials, capture, and publication checks after your commit. Implement all interfaces assigned in this phase. Inspect the available sanitized receipts. Update private progress.md in PROJECTDNA_STATE, write the genuine organizer work-log entry for this actual conversation and commit it with or after the phase changes before replying. Keep the planning pack local. No external publication in this build session.
> Repair this observed failure before repeating the phase:
> python3 exited 1. live: J1 try 2: seed 8409391: failed: the record lacks time, origin, speaker or scope; J1 try 3: seed 8409392: failed: the record lacks time, origin, speaker or scope
>
> J1 try 1: pass
> J2 try 1: pass
> J3 try 1: pass
> J4 try 1: pass
> J5 try 1: pass
> J6 try 1: pass
> J1 try 2: seed 8409391: failed: the record lacks time, origin, speaker or scope
> J2 try 2: pass
> J3 try 2: pass
> J4 try 2: pass
> J5 try 2: pass
> J6 try 2: pass
> J1 try 3: seed 8409392: failed: the record lacks time, origin, speaker or scope
> J2 try 3: pass
> J3 try 3: pass
> J4 try 3: pass
> J5 try 3: pass
> J6 try 3: pass
> secrets try 1: pass
> long try 1: pass

## What I did

- I read the plan files, private progress notes, receipts and code. No helper agents.
- One of my first commands would have printed an earlier work-log entry. The permission check denied it, and I did not retry reading any entry.
- I concluded from the code that the missing item was scope: the writer always fills the other three.
- I wrote a failing test, then made the plugin's `remember` tool send back a decision that has no task, paths or whole-project mark. A restated claim keeps where it already applied. The harness check is as strict as before and now names what is missing.
- I ran real Claude sessions as diagnostics, not acceptance trials: J1 tries 1-3, J5 tries 1-3 and J6 try 3, same seeds. All seven passed.
- From a clean clone of the fix commit: plugin validate passed, 90 tests passed, offline acceptance passed, and `./check` failed only on the README (a P6 item).
- I did not run the full live matrix and published nothing.

## Files changed

- solution/scripts/projectdna.py
- solution/dev/live.py
- solution/tests/test_applicability.py
- solution/tests/test_instructions.py
- private progress.md (not in Git)

## Where it stands

The repair is committed. The full live acceptance on this version is not run yet; the launcher does that.
