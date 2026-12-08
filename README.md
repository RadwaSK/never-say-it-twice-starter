# ProjectDNA

ProjectDNA is a Claude Code plugin that keeps project decisions in one readable file inside your checkout: who agreed, why it applies here, where it applies and when it stops. It recalls a decision only when work touches its scope, retires it when its end condition becomes true, learns a working command after a failed one, keeps written instructions current and denies a repeated violation before the tool runs.

Install name: `never-say-it-twice` (display name ProjectDNA). Plugin source: `solution/`.

## Prerequisites

- Claude Code (developed and checked with the CLI version printed by `claude --version`; the live evaluation used `claude-opus-5-5`), signed in.
- Python 3.9 or newer on `PATH` as `python3`, standard library only. macOS or Linux (the store uses `fcntl` file locks). `git` for end-condition checks.
- No API key and no extra service.

## Install

```text
/plugin install never-say-it-twice --marketplace RadwaSK/never-say-it-twice-starter
```

If your CLI version wants the two-step form:

```text
claude plugin marketplace add RadwaSK/never-say-it-twice-starter
claude plugin install never-say-it-twice@never-say-it-twice
```

Restart Claude Code after installing. To try it on a project without installing: `./try-plugin /path/to/project` (the target must be outside this repo).

## What it does

**Agreement and recall.** Say, in passing: "Leave `labels/` alone until release 5.0.0 ships. Priya asked, because the dock scanners read the current layout." Claude records it through the plugin's `remember` tool with the speaker (or "not stated"), the reason (or "not stated"), the UTC time, a source description and a scope: whole project, folders/files, or a kind of task. A later session that asks "Can I change the padding in `labels/format.py`?" receives that decision with its reason. A sibling folder such as `labels-old/` or unrelated work receives nothing. Quoted discussion and tentative ideas are not recorded as agreements.

**Expiry.** "Until release X ships" becomes a checked condition (a git tag, a version in a manifest, a project marker). Conditions are re-read at session start, before recall and before enforcement, so a new session finds out on its own that the rule is over. The record moves to history with the evidence, for example `end condition met: release tag refs/tags/v5.0.0 exists`. If a referenced path is renamed (git rename with matching content) the rule follows it; if it vanishes, the rule retires with that reason. A condition that cannot be checked stays active and is labelled uncertain.

**Learning from failure.** When a Bash command fails and a later command for the same purpose, in the same folder, succeeds, the pair is stored as a candidate fix and confirmed once the replacement is verified. A fresh session is told the working command before it repeats the failing one. One failure never creates a block.

**Clean instructions.** The `instruction` tool writes the one current line for a rule into the project's `CLAUDE.md` (or the nearest nested `CLAUDE.md`), replaces the exact outdated or equivalent line, removes duplicates and leaves everything else alone. Repeating the same correction leaves identical bytes. Edits to a line a human wrote are previewed first. The `<work-log>` block is protected: edits to it through Edit/Write/MultiEdit are denied (writes through Bash or scripts are not seen).

**Enforcement.** A written prohibition in the project's instructions (for example "never run `python3 tools/rebuild.py` directly; use `make manifest`") is bound to the action it names. The first distinct matching attempt gets a warning; the next is denied before execution by a `PreToolUse` hook, naming the written source and the allowed alternative.

```text
Denied by ProjectDNA: `python3 tools/rebuild.py` is prohibited by CLAUDE.md ("Never run ... directly; use `make manifest`").
Allowed alternative: make manifest
```

Reading, searching or merely mentioning the command never matches; a retired rule stops blocking.

**Inspect.** `/never-say-it-twice:inspect` (or `python3 -B solution/scripts/projectdna.py inspect` from a checkout) lists active and retired rules with reason, source, scope, evidence and enforcement level.

## Everything it writes

| Location | Owner | Contents | Lifecycle | Remove |
|---|---|---|---|---|
| `<project>/.projectdna/memory.json` | plugin | Rules: topic key, claim, status, speaker/role, UTC time, source description with project-relative locator, reason, scope (`whole_project`, paths, task), end condition and evidence, enforcement counters, learned command fixes, history | Kept until you delete it; retired rules stay as labelled history | `rm -r .projectdna` |
| `<project>/.projectdna/memory.lock` | plugin | Empty advisory lock file | Same | same |
| `<project>/.projectdna/sessions.json` | plugin | Session identifiers and IDs of rules already shown to Claude; no prompt text | Updated as sessions use rules; bounded to the 20 most recent sessions | `rm -r .projectdna` |
| `<project>/.projectdna/failures.json` | plugin | Recent unresolved command failures: sanitized command, project-relative folder, failure class and time; no command output | Updated as failures are matched with successful corrections; entries expire after one hour and are capped at 12 | same |
| `<project>/.projectdna/enforcement.json` | plugin | Per-rule violation counters and tool-call identifiers used to warn and deny repeated prohibited actions | Updated on matching violation attempts; capped at 100 bindings | same |
| `<project>/.projectdna/.gitignore` | plugin | The line `*`, so the store is not committed | Same | same |
| `<project>/.projectdna/.memory-*.tmp` | plugin | Temporary file for an atomic replace | Removed after each write; only a killed writer leaves one, cleaned at the next write | same |
| `<project>/CLAUDE.md` or a nested `CLAUDE.md` (also `CLAUDE.local.md`, `.claude/CLAUDE.md`, `.claude/rules/*`) | you; plugin edits one line | The current line for a rule recorded with `instruction`. Same-directory `.pdna-edit-*.tmp` while writing | Normal project file; your VCS tracks it | edit or `git checkout` |
| Claude Code's own plugin cache and settings | Claude Code | Installed plugin files | Per `claude plugin` commands | `claude plugin uninstall never-say-it-twice` |

Nothing is written under your home directory by the plugin, in logs, or in `/tmp` by design. The store directory is created with mode 0700 and the lock/store with owner-only permissions where the platform supports it; a symlinked store is refused. Writes run under an exclusive lock with an atomic same-directory replace.

## Secrets, scope and privacy

- Every durable write passes through one typed intake that accepts bounded fields only. Content that looks like a credential (keys, tokens, passwords, private keys, connection strings, `.env` and similar sources) is rejected before any record, instruction line, cache or log exists, and inputs are not hashed or logged. Full prompts, tool output, transcripts and environment dumps are never stored. Failed-command learning keeps only an action family, a project-relative folder and the failure class, not arguments or output.
- The acceptance harness plants canary secrets in four sources and checks that no file under the target holds one after a restart (0 found in the last run).
- Rules are keyed to the canonical checkout: subfolders map to the same project; adjacent repos and linked worktrees stay separate. Path matching is by path component (`labels/` is not `labels-old/`).

## Network and model calls

The plugin makes **no network requests and no separate model or API calls**. Memory writing, retrieval, expiry checks and enforcement all run locally in Python scripts. It uses the already running Claude Code session: a hook adds a short context note and Claude calls the local `remember`, `instruction` and `explain` tools (a local stdio server started from `solution/.mcp.json`). The unit suite runs with networking denied. Running Claude Code itself, and the live evaluation, use your account's normal Claude usage.

## Limitations

- Capture of agreements depends on Claude choosing to call `remember` after the hook's prompt; unusual phrasing may be missed.
- Enforcement covers supported actions: direct invocation of a named command or script, and edits to a named file or folder. Equivalent actions it cannot recognise (for example a script that writes the file indirectly) are not blocked.
- Conditions it cannot check stay active and uncertain rather than expiring.
- macOS and Linux only; no Windows file locking.
- Local results are local observations, not an official score.

## Test and demo

```text
python3 -B -m unittest discover -s solution/tests -q                # offline unit suite (run from the repo root)
python3 -B solution/dev/accept.py offline --out /tmp/pdna-receipts     # J1-J6 scenarios through the real hooks, no account
python3 -B solution/dev/accept.py live --out /tmp/pdna-receipts        # real Claude sessions; uses account usage
claude plugin validate solution
./check
```

Last full run on the submitted plugin tree: unit suite 91 tests passing, offline J1-J6 and controls passing, live 18 of 18 job trials plus the longer lifecycle, the secret trial and a local marketplace install passing, using `claude-opus-5-5` (about ten minutes). Earlier failed live trials were repaired and rerun on new revisions; their receipts are not part of that run.

Screen demo: `python3 -B solution/dev/demo.py walkthrough` creates a synthetic "label desk" project outside this repo and walks through each behaviour in real sessions started with `./try-plugin`. `solution/dev/fixture.py` generates the practice project.

## Repository layout

```text
solution/            the plugin (hooks, scripts, tests, dev harness, MCP config)
.claude-plugin/      marketplace entry pointing at ./solution
.worklog/            work log kept during the build
try-plugin, check    organizer helpers, unchanged
```
