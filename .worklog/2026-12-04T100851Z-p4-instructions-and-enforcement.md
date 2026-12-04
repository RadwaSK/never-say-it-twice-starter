**Their words:**

> Execute only P4 in projectdna-plan/02-PHASES.md, end to end. Read root CLAUDE.md, projectdna-plan/01-BRIEF.md and the applicable evaluation/release instructions. Use the existing checkout and your normal Claude Code tools. Work autonomously. The top-level launcher handles live trials, capture, and publication checks after your commit. Implement all interfaces assigned in this phase. Inspect the available sanitized receipts. Update private progress.md in PROJECTDNA_STATE, write the genuine organizer work-log entry for this actual conversation and commit it with or after the phase changes before replying. Keep the planning pack local. No external publication in this build session.

**What I did:**

- This message appears to be the automated phase prompt from the local build launcher, not something typed by hand.
- I read the instructions, planning notes, existing code and the one sanitized receipt (a passing P1 smoke result, which does not cover this phase). No helper agent was used.
- I added an editor for the target project's instruction files: preview, replace the outdated line, remove duplicates, and keep lines the plugin wrote current.
- I added enforcement of prohibitions: a warning on the first distinct attempt, then a PreToolUse denial. I added an inspect view and a command for it.
- I narrowed the reading of prohibitions so that a limit on a file's content does not block every edit to the file.
- Some test runs failed while I worked (a wrong name in a test helper, then parsing of bulleted and "must never be" lines); I fixed them. Final run: 80 tests passed. `claude plugin validate solution` passed. `./check` gave 1 FAIL (README, still the brief), 0 WARN.
- I did not run a live trial of the plugin in a real session. I updated the private progress notes. I did not publish or push anything.

**Files changed:**

- solution/scripts/instructions.py
- solution/scripts/enforce.py
- solution/scripts/projectdna.py
- solution/hooks/hooks.json
- solution/commands/inspect.md
- solution/tests/test_enforce.py
- solution/tests/test_instructions.py
- .worklog/2026-12-04T100851Z-p4-instructions-and-enforcement.md

**Where it stands:** P4 is done offline and committed. Behavior in a real session (the denial, the instruction tool and its approval prompt) is not yet verified; that is for the launcher's trials.
