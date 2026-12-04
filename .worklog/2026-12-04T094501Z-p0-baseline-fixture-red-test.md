**Their words:**

> Execute only P0 in projectdna-plan/02-PHASES.md, end to end. Read root CLAUDE.md, projectdna-plan/01-BRIEF.md and the applicable evaluation/release instructions. Use the existing checkout and your normal Claude Code tools. Work autonomously. The top-level launcher handles live trials, capture, and publication checks after your commit. Implement all interfaces assigned in this phase. Inspect the available sanitized receipts. Update private progress.md in PROJECTDNA_STATE, write the genuine organizer work-log entry for this actual conversation and commit it with or after the phase changes before replying. Keep the planning pack local. No external publication in this build session.

**What I did:**

- This message appears to be the automated phase prompt from the local build launcher, not something typed by hand.
- I did P0 myself, with no helper agents. I read the instructions, the planning notes, `check`, `try-plugin` and the launcher.
- I ran the baseline: `./check` gave 2 FAIL (empty solution, template README) and 1 WARN (no work log); `./try-plugin .` exited 2 as designed. I found no sanitized receipts to inspect.
- I added a seeded practice-project generator, planned J1 to J6 oracles, fixture tests, and a teach-then-recall test.
- Test run: 5 tests, 4 passed, 1 failed on purpose because no hooks are registered yet.
- I wrote private progress notes with the planned store schema and write locations.
- I did not publish or push anything.

**Files changed:**

- solution/dev/fixture.py
- solution/tests/test_fixture.py
- solution/tests/test_memory.py
- solution/tests/ORACLES.md
- .worklog/2026-12-04T094501Z-p0-baseline-fixture-red-test.md

**Where it stands:** P0 is done. The failing test is left for P1 to make pass. The README is still the challenge brief, which a later phase replaces.
