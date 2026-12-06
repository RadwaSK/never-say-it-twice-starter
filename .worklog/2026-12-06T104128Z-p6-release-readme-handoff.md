# P6: release README, demo steps and handoff

## Their words

[pasted: automated phase prompt, about 1 line: execute only P6 in projectdna-plan/02-PHASES.md end to end; read the root instructions, brief and release instructions; inspect receipts; update private progress; write the work-log entry and commit; keep the planning pack local; no external publication]

## What I did

- I read the plan files, the private progress notes and the latest receipts (live 18 of 18 on the current plugin tree, offline passing). No helper agents.
- I replaced the root README with the ProjectDNA guide: install commands, what it does, a table of every durable write, secret handling, a statement that the plugin makes no network or model calls, limitations and the test commands.
- I ran the unit suite (91 passed), `claude plugin validate solution` (passed) and `./check` (exit 0, no WARN). I fixed the unit-suite command in the README after the first version failed.
- I ran `accept.py demo`. It returned `needs_owner_capture` because a headless run cannot record only one terminal, so no video exists. I wrote the recording steps and a private `handoff.md` and `progress.md` entry outside Git.
- I did not push or publish anything, and I did not verify a public install.

## Files changed

- README.md
- .worklog/ (this entry)
- private handoff.md, recording-steps.md and progress.md (not in Git)

## Where it stands

Local-ready. One owner action remains: record the screen demo (recording-steps.md), then the owner publishes and the launcher checks the public install.
