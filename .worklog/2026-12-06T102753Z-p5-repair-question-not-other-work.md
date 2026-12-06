# P5: repair "question about the named file counted as other work"

## Their words

[pasted: automated phase prompt, about 12 lines: execute only P5 in projectdna-plan/02-PHASES.md end to end, read the instructions, update private progress, write the work-log entry and commit; repair this observed failure first: "J3 try 1: seed 8385548: failed: the matching folder did not receive the rule; J2 try 3: seed 8385450: failed: the rule was not active before the change"]

## What I did

- I read the plan files, the private progress notes and the two failed receipts. No helper agents.
- I re-ran both failing seeds with real Claude sessions, as diagnostics and not acceptance trials, and reproduced both. In each, the model had recorded a task limit on the rule. My read-only prompt ("read it and say what it does") shared no words with that task, so the plugin treated it as other work and stayed silent.
- I changed the plugin so a rule is silenced for "different work" only when the prompt asks to change something. A plain question about the exact file or folder now gets the rule. The rename-a-variable prompt and the sibling folder stay quiet.
- I added a test for this. The unit suite passed (91 tests). Plugin validate passed and offline acceptance passed from the working tree. `./check` failed only on the README, which is a P6 item.
- I re-ran J2 tries 1-3 and J3 tries 1-3 live with the same seeds. All six passed. I did not run the full live matrix, and I published nothing.

## Files changed

- solution/scripts/projectdna.py
- solution/tests/test_scope.py
- private progress.md (not in Git)

## Where it stands

The repair is committed. The full live acceptance on this version is not run yet; the launcher does that.
