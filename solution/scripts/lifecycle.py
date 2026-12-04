"""Is a rule still true? Read cheap signals from the checkout. Reads only, no writes.

End conditions answer "met", "pending" or "unknown", with a one-line piece of evidence.
Anchored paths answer "here", "moved" or "gone".
"""
import difflib
import json
import os
import re
import subprocess
import time
from pathlib import Path

KINDS = {  # end-condition kind -> the fields it needs
    "release": ("version",),
    "tag": ("tag",),
    "version": ("path", "version"),
    "marker": ("path", "key", "value"),
    "file_exists": ("path",),
    "file_absent": ("path",),
    "merged": ("ref",),
    "date": ("date",),
    "stated": ("text",),
}
MAX_READ = 256 * 1024
MAX_CANDIDATES = 200
MAX_TREE = 50
ARCHIVE = re.compile(r"(?:^|[/_.-])(?:archiv\w*|attic|backup|bak|deprecated|legacy|old|trash)"
                     r"(?:$|[/_.-])", re.I)


def git(root, *args):
    """Output of a read-only git command, or None if it failed."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_OPTIONAL_LOCKS"] = "0"
    try:
        done = subprocess.run(
            ["git", "-C", str(root), "-c", "core.fsmonitor=false", "-c", "core.quotepath=false",
             *args], env=env, capture_output=True, timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.decode("utf-8", "replace") if done.returncode == 0 else None


def head(root):
    found = git(root, "rev-parse", "--verify", "-q", "HEAD")
    return found.strip() if found else None


def read(root, relative):
    """Text of a regular file inside the checkout, or None."""
    path = (root / relative).resolve()
    if root not in path.parents or not path.is_file():
        return None
    try:
        with path.open("rb") as handle:
            return handle.read(MAX_READ).decode("utf-8", "replace")
    except OSError:
        return None


def numbers(version):
    """'v2.0.0' -> (2,). None when it is not a plain release number."""
    match = re.fullmatch(r"(?:v|release[-_/]?)?(\d+(?:\.\d+)*)", version.strip(), re.I)
    if not match:
        return None
    parts = [int(p) for p in match.group(1).split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


# ---------------------------------------------------------------- conditions

def manifest_version(path, text):
    if path.endswith(".json"):
        try:
            return str(json.loads(text)["version"])
        except (ValueError, KeyError, TypeError):
            return None
    if path.endswith(".toml"):
        match = re.search(r"""(?m)^version\s*=\s*["']([^"']+)["']""", text)
    else:
        match = re.search(r"(?<![\w.])v?(\d+(?:\.\d+)+)(?![\w.+-])", text)
    return match.group(1) if match else None


def marker_values(text, key):
    """Every value assigned to `key`, ignoring comments, quoting and spacing."""
    pattern = re.compile(r"""^\s*(?:export\s+)?["']?%s["']?\s*[:=]\s*(.*?)\s*,?\s*$"""
                         % re.escape(key))
    found = []
    for line in text.splitlines():
        match = pattern.match(re.sub(r"\s(?:#|//).*$", "", line))
        if match:
            found.append(match.group(1).strip("\"' ").casefold())
    return found


def check(root, until):
    """(state, evidence) for one end condition."""
    kind = until.get("kind")
    try:
        if kind == "release":
            want = numbers(until["version"])
            tags = git(root, "tag", "-l")
            if want is None or tags is None:
                return "unknown", "release tags could not be read"
            for tag in tags.split():
                if numbers(tag) == want:
                    return "met", "release tag refs/tags/%s exists" % tag
            return "pending", "no tag for release %s yet" % until["version"]
        if kind == "tag":
            tags = git(root, "tag", "-l")
            if tags is None:
                return "unknown", "tags could not be read"
            if until["tag"] in tags.split():
                return "met", "tag refs/tags/%s exists" % until["tag"]
            return "pending", "tag %s does not exist yet" % until["tag"]
        if kind == "version":
            path = until["path"]
            text = read(root, path)
            found = numbers(manifest_version(path, text) or "") if text is not None else None
            want = numbers(until["version"])
            if found is None or want is None:
                return "unknown", "no readable version in %s" % path
            if found >= want:
                return "met", "%s now states version %s or later" % (path, until["version"])
            return "pending", "%s is still below version %s" % (path, until["version"])
        if kind == "marker":
            path, key, value = until["path"], until["key"], until["value"]
            text = read(root, path)
            values = marker_values(text, key) if text is not None else []
            if not values:
                return "unknown", "%s has no readable %s entry" % (path, key)
            if values[-1] == value.casefold():
                return "met", "%s now sets %s to %s" % (path, key, value)
            return "pending", "%s does not yet set %s to %s" % (path, key, value)
        if kind in ("file_exists", "file_absent"):
            exists = (root / until["path"]).exists()
            state = "exists" if exists else "does not exist"
            met = exists == (kind == "file_exists")
            return "met" if met else "pending", "%s %s" % (until["path"], state)
        if kind == "merged":
            ref = until["ref"]
            sha = git(root, "rev-parse", "--verify", "-q", "--end-of-options", ref + "^{commit}")
            if not sha or not head(root):
                return "unknown", "ref %s cannot be resolved here" % ref
            if git(root, "merge-base", "--is-ancestor", sha.strip(), "HEAD") is not None:
                return "met", "%s (%s) is merged into HEAD" % (ref, sha[:7])
            return "pending", "%s is not merged into HEAD" % ref
        if kind == "date":
            today = time.strftime("%Y-%m-%d", time.gmtime())
            if today >= until["date"]:
                return "met", "the date %s has been reached" % until["date"]
            return "pending", "the date %s is in the future" % until["date"]
    except (KeyError, TypeError, AttributeError, OSError, ValueError):
        return "unknown", "end condition could not be evaluated"
    return "unknown", "not machine-checkable"


# ---------------------------------------------------------------- anchored paths

def anchor(root, relative):
    """Remember where a scoped path stood, if it exists now."""
    path = root / relative
    if not path.exists():
        return None
    commit = head(root)
    if commit and git(root, "cat-file", "-e", "%s:%s" % (commit, relative)) is None:
        commit = None  # not committed yet: only existence can be checked later
    return {"path": relative, "kind": "dir" if path.is_dir() else "file", "commit": commit}


def lines(text):
    return [line.strip() for line in text.splitlines() if line.strip()]


def similarity(old, new):
    return difflib.SequenceMatcher(None, lines(old)[:2000], lines(new)[:2000],
                                   autojunk=False).ratio()


def changes(root, commit):
    """(renames old->new, files that are new since `commit`, including untracked)."""
    diff = git(root, "diff", "-M60%", "--name-status", "--no-ext-diff", "--no-textconv", "-z",
               commit, "--") or ""
    fields = [f for f in diff.split("\0") if f]
    renames, added, index = {}, [], 0
    while index < len(fields):
        status = fields[index]
        if status[0] in "RC":
            if status[0] == "R":
                renames[fields[index + 1]] = fields[index + 2]
            added.append(fields[index + 2])
            index += 3
        else:
            if status[0] == "A":
                added.append(fields[index + 1])
            index += 2
    others = git(root, "ls-files", "--others", "--exclude-standard", "-z") or ""
    added += [f for f in others.split("\0") if f and not f.startswith(".projectdna/")]
    return renames, added[:MAX_CANDIDATES]


def destination(root, old, relative, renames, added):
    """Where the content of a committed file went, only when exactly one place is convincing."""
    new = renames.get(relative)
    if new and (root / new).is_file():
        return new
    if len(lines(old)) < 3:
        return None  # too little content to identify
    matches = []
    for candidate in added:
        text = read(root, candidate) if candidate != relative else None
        if text is not None and similarity(old, text) >= 0.6:
            matches.append(candidate)
    return matches[0] if len(matches) == 1 else None


def locate(root, spot):
    """(state, path, evidence) for one anchored path."""
    path, commit = spot["path"], spot.get("commit")
    exists = (root / path).is_dir() if spot.get("kind") == "dir" else (root / path).is_file()
    known = commit and git(root, "cat-file", "-e", "%s:%s" % (commit, path)) is not None
    if not known:
        if exists:
            return "here", path, ""
        return "gone", path, "%s no longer exists" % path
    since = "git history from %s" % commit[:7]
    if spot.get("kind") != "dir":
        old = git(root, "show", "%s:%s" % (commit, path)) or ""
        if exists:
            now = read(root, path) or ""
            if len(lines(old)) < 3 or similarity(old, now) >= 0.2:
                return "here", path, ""
        new = destination(root, old, path, *changes(root, commit))
        why = "%s now holds unrelated content" % path if exists else "%s no longer exists" % path
    else:
        tree = git(root, "ls-tree", "-r", "--name-only", "-z", commit, "--", path) or ""
        files = [f for f in tree.split("\0") if f][:MAX_TREE]
        if exists and any((root / f).is_file() for f in files):
            return "here", path, ""
        renames, added = changes(root, commit)
        votes = {}
        for name in files:
            target = destination(root, git(root, "show", "%s:%s" % (commit, name)) or "", name,
                                 renames, added)
            tail = name[len(path):]
            if target and target.endswith(tail):
                prefix = target[:-len(tail)]
                votes[prefix] = votes.get(prefix, 0) + 1
        best = max(votes, key=votes.get) if votes else None
        new = best if best and votes[best] * 2 > len(files) else None
        if new == path:
            return "here", path, ""
        why = "%s no longer holds its recorded files" % path
    if new is None:
        return "gone", path, "%s (checked %s)" % (why, since)
    if ARCHIVE.search(new) and not ARCHIVE.search(path):
        return "gone", path, "%s was archived to %s (%s)" % (path, new, since)
    return "moved", new, "%s was renamed to %s (%s)" % (path, new, since)


def advance(root, spot):
    """Keep an anchor near HEAD so gradual edits never look like replaced content."""
    commit = head(root)
    if spot.get("kind") == "dir" or not commit or spot.get("commit") == commit:
        return False
    committed = git(root, "show", "%s:%s" % (commit, spot["path"]))
    now = read(root, spot["path"])
    if committed is None or now is None or similarity(committed, now) < 0.6:
        return False
    spot["commit"] = commit
    return True


def follow(root, spot):
    """Track one scoped path: (state, current path, evidence, whether the anchor changed).

    `path` and `commit` stay as recorded, so another branch can still find the original.
    `now` and `now_commit` follow a committed rename, so later edits there stay recognised.
    """
    original = spot["path"]
    if spot.get("now"):
        later = {"path": spot["now"], "kind": spot.get("kind"), "commit": spot.get("now_commit")}
        state, current, evidence = locate(root, later)
        if state != "gone":
            changed = state == "here" and advance(root, later)
            if changed:
                spot["now_commit"] = later["commit"]
            evidence = evidence or "%s was renamed to %s" % (original, current)
            return "here" if current == original else "moved", current, evidence, changed
    state, current, evidence = locate(root, spot)
    changed = False
    if state == "here":
        changed = advance(root, spot)
    elif state == "moved":
        commit = head(root)
        if (spot.get("now") != current and commit
                and git(root, "cat-file", "-e", "%s:%s" % (commit, current)) is not None):
            spot["now"], spot["now_commit"] = current, commit
            changed = True
    return state, current, evidence, changed


# ---------------------------------------------------------------- one rule

def evaluate(root, rule, safe):
    """Bring one rule's lifecycle up to date in place. True when the record changed.

    `safe(text)` says whether a repository-derived string may be stored.
    A rule retired by a check is checked again, so a branch switch can bring it back.
    One retired by a person, or replaced by a newer record, is never revisited.
    """
    retired = rule.get("retired") or {}
    if not (rule.get("status") == "agreed"
            or rule.get("status") == "retired" and retired.get("by") == "check"):
        return False
    changed, reason = False, None
    # Without a committed copy there is nothing to prove a later file is the same one.
    if retired.get("cause") == "scope" and not all(
            s.get("commit") for s in rule.get("anchors", [])):
        return False

    until = rule.get("until") or {}
    if until:
        state, evidence = check(root, until)
        if state == "met":
            reason = "end condition met: " + evidence
        elif retired.get("cause") == "condition":
            # Expiry is final along this line of history, and undone only off it.
            seen = retired.get("head")
            if state == "unknown" or not seen or git(
                    root, "merge-base", "--is-ancestor", seen, "HEAD") is not None:
                return False

    moved, evidence_list, paths = False, [], []
    spots = {s["path"]: s for s in rule.get("anchors", [])}
    for original in rule["scope"]["paths"]:
        spot = spots.get(original)
        if not spot:
            paths.append(original)
            continue
        state, current, evidence, tracked = follow(root, spot)
        changed |= tracked
        if state == "here":
            paths.append(original)
        elif state == "moved" and safe(current):
            moved = True
            paths.append(current)
            evidence_list.append(evidence)
        else:
            evidence_list.append(evidence if safe(evidence) else "a scoped path is gone")
    if rule["scope"]["paths"] and not paths and not reason:
        reason = "scope gone: " + "; ".join(evidence_list)

    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    if reason:
        cause = "condition" if reason.startswith("end condition") else "scope"
        if rule["status"] != "retired" or retired.get("cause") != cause:
            rule["status"] = "retired"
            rule["retired"] = {"by": "check", "cause": cause, "at": now, "evidence": reason,
                               "head": head(root)}
            changed = True
        return changed
    if rule["status"] == "retired":
        rule["status"] = "agreed"
        del rule["retired"]
        changed = True
    if moved or (rule["scope"]["paths"] and len(paths) < len(rule["scope"]["paths"])):
        if (rule.get("moved") or {}).get("paths") != paths:
            rule["moved"] = {"paths": paths, "at": now, "evidence": "; ".join(evidence_list)}
            changed = True
    elif "moved" in rule:
        del rule["moved"]
        changed = True
    return changed
