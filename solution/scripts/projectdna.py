#!/usr/bin/env python3
"""ProjectDNA: project memory in <checkout>/.projectdna/memory.json.

    projectdna.py record   one typed observation as JSON on stdin
    projectdna.py hook     one Claude Code hook event as JSON on stdin
    projectdna.py mcp      stdio MCP server exposing the `remember` tool
    projectdna.py inspect  print retained rules, written prohibitions and enforcement

Standard library only. No network or model calls. Every new fact goes through `record()`,
which validates the whole observation before anything touches disk. Instruction files only
ever receive the text of such a record.
"""
import contextlib
import fcntl
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

import enforce
import instructions
import labelled
import lifecycle
import recovery
import targets

STORE_DIR = ".projectdna"
STORE_NAME = "memory.json"
LOCK_NAME = "memory.lock"
SEEN_NAME = "sessions.json"
FAILED_NAME = "failures.json"
ENFORCED_NAME = "enforcement.json"
MAX_ENFORCED = 100
MAX_FAILURES = 12
FAILURE_TTL = 3600
MAX_SESSIONS = 20
ACTIONS = ("read", "edit", "run")
TMP_PREFIX = ".memory-"
MAX_INPUT = 64 * 1024
MAX_STORE = 1024 * 1024
MAX_RULES = 300
MAX_CONTEXT = 2000
MAX_RECALLED = 3
NOT_STATED = "not stated"
PREFIX = "mcp__plugin_never-say-it-twice_memory__"
TOOL = PREFIX + "remember"
EDIT_TOOL = PREFIX + "instruction"
EXPLAIN_TOOL = PREFIX + "explain"


class Rejected(Exception):
    """Refused observation. The message never repeats the submitted content."""


# ---------------------------------------------------------------- project

def project_root(start=None):
    """The canonical checkout holding `start`. Linked worktrees stay separate."""
    base = Path(start or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()).resolve()
    home = Path.home().resolve()
    for folder in (base, *base.parents):
        if folder != base and folder == home:
            break
        if (folder / ".git").exists() or (folder / STORE_DIR / STORE_NAME).is_file():
            return folder
    return base


# ---------------------------------------------------------------- intake

SENSITIVE = re.compile(
    r"pass[ _-]?(?:word|wd|phrase|code)|\bpwd\b|secret|token|credential|bearer|cookie|"
    r"confidential|authorization|(?:api|access|private|signing|encryption|ssh|license)[ _-]?key|"
    r"\bpin\b\s*(?:code|number|is|=|:)|\bssn\b|\.env\b|\.pem\b|\bid_(?:rsa|ed25519)\b|\.netrc\b|"
    r"\botp\b|connection string", re.I)
SHAPES = [re.compile(p) for p in (
    r"sk-[A-Za-z0-9_-]{8,}", r"gh[pousr]_[A-Za-z0-9]{16,}", r"github_pat_", r"AKIA[0-9A-Z]{12,}",
    r"xox[abprs]-", r"-----BEGIN", r"eyJ[A-Za-z0-9_-]{10,}",
    r"[A-Za-z][A-Za-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@",
    r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}",
    r"\b[A-Z][A-Z0-9_]{2,}\s*=\s*\S+",
    r"\d{9,}",
)]


def looks_sensitive(text):
    if SENSITIVE.search(text) or any(p.search(text) for p in SHAPES):
        return True
    for part in re.split(r"[^A-Za-z0-9]+", text):
        # Long unbroken runs, or runs mixing letters and digits, read as keys.
        if len(part) >= 32 or (len(part) >= 8 and re.search(r"\d", part)
                               and re.search(r"[A-Za-z]", part)):
            return True
    return False


def text_field(data, name, limit, required=False, default=""):
    value = data.get(name)
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise Rejected("missing field: " + name)
        return default
    if not isinstance(value, str):
        raise Rejected("field must be text: " + name)
    value = " ".join(value.split())
    if len(value) > limit:
        raise Rejected("field too long: %s (limit %d)" % (name, limit))
    if any(ord(c) < 32 for c in value):
        raise Rejected("control characters in field: " + name)
    if looks_sensitive(value):
        raise Rejected("sensitive content; nothing was stored")
    return value


def list_field(data, name, count, limit):
    value = data.get(name) or []
    if not isinstance(value, list) or len(value) > count:
        raise Rejected("field must be a list of at most %d: %s" % (count, name))
    return [text_field({name: v}, name, limit, required=True) for v in value]


def relative_path(root, raw):
    path = Path(raw)
    if ".." in path.parts or raw.startswith("~"):
        raise Rejected("scope path must stay inside the project")
    full = (path if path.is_absolute() else root / path).resolve()
    if full != root and root not in full.parents:
        raise Rejected("scope path must stay inside the project")
    return full.relative_to(root).as_posix()


def observation(root, data):
    """Validate untrusted input into the bounded fields that may be stored."""
    if not isinstance(data, dict):
        raise Rejected("observation must be an object")
    allowed = {"session_id", "key", "claim", "status", "speaker", "rationale", "scope",
               "source", "keywords", "until", "forbid"}
    if set(data) - allowed:
        raise Rejected("unknown fields; nothing was stored")
    scope = data.get("scope") or {}
    if not isinstance(scope, dict) or set(scope) - {"paths", "task", "actions",
                                                    "whole_project"}:
        raise Rejected("scope accepts only paths, task, actions and whole_project")
    whole = scope.get("whole_project", False)
    if not isinstance(whole, bool):
        raise Rejected("scope.whole_project must be true or false")
    key = text_field(data, "key", 80, required=True).lower()
    if not re.fullmatch(r"[a-z0-9]+(?:[._-][a-z0-9]+)*", key):
        raise Rejected("key must be a short dotted topic name")
    status = data.get("status")
    if status not in ("agreed", "candidate", "ended"):
        raise Rejected("status must be agreed, candidate or ended")
    actions = scope.get("actions") or []
    if not isinstance(actions, list) or any(a not in ACTIONS for a in actions):
        raise Rejected("scope actions may only be read, edit or run")
    named = {relative_path(root, p) for p in list_field(scope, "paths", 8, 200)}
    paths = sorted(named - {"."})
    session = data.get("session_id")
    if not (isinstance(session, str) and (
            re.fullmatch(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", session)
            or re.fullmatch(r"session-[a-z0-9]{1,8}", session))):
        session = "unknown"
    rule = {
        "key": key,
        "claim": text_field(data, "claim", 300, required=True),
        "status": status,
        "speaker": text_field(data, "speaker", 80, default=NOT_STATED),
        "rationale": text_field(data, "rationale", 300, default=NOT_STATED),
        "scope": {"paths": paths, "task": text_field(scope, "task", 80)},
        "origin": {"event": "user statement", "session_id": session,
                   "source": text_field(data, "source", 120, default="user prompt")},
        "keywords": list_field(data, "keywords", 8, 30),
    }
    if (whole or "." in named) and not paths and not rule["scope"]["task"]:
        rule["scope"]["whole_project"] = True
    if actions:
        rule["scope"]["actions"] = sorted(set(actions))
    forbid = prohibition(root, data.get("forbid"))
    if forbid:
        rule["forbid"] = forbid
    until = condition(root, data.get("until"))
    if until:
        rule["until"] = until
    return rule


def prohibition(root, value):
    """The action a rule forbids: running commands or changing project paths."""
    if not value:
        return None
    if not isinstance(value, dict) or set(value) != {"action", "targets"} \
            or value["action"] not in enforce.ACTIONS:
        raise Rejected("forbid needs action run or edit, and targets")
    found = list_field(value, "targets", 8, 160)
    if value["action"] == "edit":
        found = [relative_path(root, p) for p in found]
    found = sorted(set(found) - {".", ""})
    if not found:
        raise Rejected("forbid needs at least one target inside the project")
    return {"action": value["action"], "targets": found}


def condition(root, value):
    """A bounded end condition. Plain text is kept as a statement nobody can verify."""
    if value is None or value == "":
        return None
    if isinstance(value, str):
        value = {"kind": "stated", "text": value}
    if not isinstance(value, dict) or value.get("kind") not in lifecycle.KINDS:
        raise Rejected("until needs a supported kind: " + ", ".join(lifecycle.KINDS))
    needed = lifecycle.KINDS[value["kind"]]
    if set(value) - {"kind", "text", *needed}:
        raise Rejected("until has fields its kind does not use")
    result = {"kind": value["kind"]}
    for name in needed:
        result[name] = text_field(value, name, 160, required=True)
    if value.get("text"):
        result["text"] = text_field(value, "text", 160)
    if "path" in result:
        result["path"] = relative_path(root, result["path"])
    if result.get("ref", "").startswith("-"):
        raise Rejected("ref is not a valid Git name")
    if "version" in result and lifecycle.numbers(result["version"]) is None:
        raise Rejected("version must be a release number")
    if "date" in result and not re.fullmatch(r"\d{4}-\d\d-\d\d", result["date"]):
        raise Rejected("date must be YYYY-MM-DD")
    if "key" in result and looks_sensitive(result["key"] + " is " + result["value"]):
        raise Rejected("sensitive content; nothing was stored")
    return result


# ---------------------------------------------------------------- store

def load(root):
    """Rules on disk. Raises Rejected for a store that must not be overwritten."""
    folder = root / STORE_DIR
    path = folder / STORE_NAME
    if folder.is_symlink() or path.is_symlink():
        raise Rejected("memory store is a symlink; refusing to use it")
    if not path.exists():
        return {"version": 1, "rules": []}
    try:
        if path.stat().st_size > MAX_STORE:
            raise Rejected("memory store is too large")
        data = json.loads(path.read_text(encoding="utf-8"))
        if data["version"] != 1 or not all(
                isinstance(r["key"], str) and isinstance(r["claim"], str)
                and isinstance(r["scope"]["paths"], list)
                and len(paths_of(r)) == len((r.get("moved") or {}).get("paths")
                                            or r["scope"]["paths"])
                for r in data["rules"]):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise Rejected("memory store is unreadable; left untouched")
    return data


@contextlib.contextmanager
def locked(root):
    folder = root / STORE_DIR
    if folder.is_symlink():
        raise Rejected("memory store is a symlink; refusing to use it")
    folder.mkdir(mode=0o700, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(folder, 0o700)
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(folder / LOCK_NAME, flags, 0o600), "r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        ignore = folder / ".gitignore"
        if not ignore.exists():
            ignore.write_text("*\n")
        # Only a killed writer leaves one behind; nobody else writes while we hold the lock.
        for stale in folder.glob(TMP_PREFIX + "*"):
            stale.unlink()
        yield folder


def save(folder, data, target=STORE_NAME):
    handle, name = tempfile.mkstemp(prefix=TMP_PREFIX, suffix=".tmp", dir=folder)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump(data, out, indent=2, ensure_ascii=False)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        os.replace(name, folder / target)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(name)


def same(a, b):
    return a.casefold().rstrip(". ") == b.casefold().rstrip(". ")


def storable(text):
    return not (SENSITIVE.search(text) or any(p.search(text) for p in SHAPES[:-2]))


def paths_of(rule):
    """Where the rule applies now: its proven new location, else where it was recorded."""
    paths = (rule.get("moved") or {}).get("paths") or rule["scope"]["paths"]
    return [p for p in paths if isinstance(p, str) and not p.startswith(("/", "~"))
            and ".." not in p.split("/")]


def now_utc():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def evaluate(root, rule):
    if "recovery" not in rule:
        return lifecycle.evaluate(root, rule, storable)
    try:
        return recovery.revalidate(root, rule, now_utc())
    except (KeyError, TypeError, AttributeError):
        return False


def refresh(root, store):
    return [evaluate(root, r) for r in store["rules"]].count(True)


def current(root):
    """Rules with their lifecycle checked right now. Persisting the result is best effort."""
    store = load(root)
    if not refresh(root, store):
        return store["rules"]
    with contextlib.suppress(OSError, Rejected):
        with locked(root) as folder:
            fresh = load(root)
            if refresh(root, fresh):
                save(folder, fresh)
            return fresh["rules"]
    return store["rules"]


def retire(store, rule):
    """A person says an agreement is over."""
    found = [r for r in store["rules"] if r["key"] == rule["key"]
             and (r["status"] == "agreed" or r.get("retired", {}).get("by") == "check")
             and (not rule["scope"]["paths"] or paths_of(r) == rule["scope"]["paths"])]
    if not found:
        raise Rejected("no active rule with that key")
    for old in found:
        old["status"] = "retired"
        old["retired"] = {"by": "user", "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                          "evidence": "%s (said by %s, session %s)"
                          % (rule["claim"], rule["speaker"], rule["origin"]["session_id"])}
    return found[-1]


def keep_applicability(new, old):
    """For a restated claim: rewording where it applies is not a new decision."""
    task = old.get("task", "")
    if old.get("whole_project") and not new["paths"]:
        new["task"], new["whole_project"] = "", True
    elif not new["task"] or words(new["task"]) & words(task):
        new["task"] = task
    if new["task"]:
        new.pop("whole_project", None)


def require_applicability(root, data):
    """A decision from the session must say where it applies, so the record can show it."""
    rule = observation(root, data)
    scope = rule["scope"]
    if rule["status"] != "ended" and not (scope["paths"] or scope["task"]
                                          or scope.get("whole_project")):
        raise Rejected("say where this applies, then call again: scope.task (the kind of work, "
                       "e.g. 'reprint notes'), scope.paths (files or folders), or "
                       "scope.whole_project=true only if it covers all work in this project")


def record(root, data):
    """The only durable write of a rule. Returns (outcome, rule)."""
    rule = observation(root, data)  # validate fully before creating anything
    if rule["status"] == "ended":
        load(root)
        if not (root / STORE_DIR / STORE_NAME).is_file():
            raise Rejected("no active rule with that key")
        with locked(root) as folder:
            store = load(root)
            old = retire(store, rule)
            save(folder, store)
            instructions.sync(root, store["rules"])
        return "retired", old
    if "until" in rule:
        state, evidence = lifecycle.check(root, rule["until"])
        if state == "met":
            raise Rejected("end condition is already true (%s); nothing was stored. Check it "
                           "with the user." % evidence)
    anchors = [a for a in (lifecycle.anchor(root, p) for p in rule["scope"]["paths"]) if a]
    if anchors:
        rule["anchors"] = anchors
    with locked(root) as folder:
        store = load(root)
        refresh(root, store)
        rules = store["rules"]
        peers = [r for r in rules
                 if (r["status"] in ("agreed", "candidate")
                     or r.get("retired", {}).get("by") == "check")
                 and r["key"] == rule["key"] and paths_of(r) == rule["scope"]["paths"]]
        old = next((r for r in peers if r["status"] == rule["status"]), None)
        agreed = next((r for r in peers if r["status"] == "agreed"), None)
        if rule["status"] == "candidate" and agreed and same(agreed["claim"], rule["claim"]):
            return "unchanged", agreed
        if old and same(old["claim"], rule["claim"]):
            # A repeat changes nothing; a clarification keeps what it did not restate.
            for name in ("speaker", "rationale"):
                if rule[name] == NOT_STATED:
                    rule[name] = old[name]
            keep_applicability(rule["scope"], old["scope"])
            if "actions" in old["scope"]:
                rule["scope"].setdefault("actions", old["scope"]["actions"])
            for name in ("until", "forbid"):
                if name in old:
                    rule.setdefault(name, old[name])
            if (all(same(rule[n], old[n]) for n in ("speaker", "rationale"))
                    and dict(rule["scope"], paths=[]) == dict(old["scope"], paths=[])
                    and rule.get("until") == old.get("until")
                    and rule.get("forbid") == old.get("forbid")):
                return "unchanged", old
        now = now_utc()
        number = 1 + max((int(r["id"][1:]) for r in rules), default=0)
        rule = dict(id="r%d" % number, observed_at=now, **rule)
        replaced = [r for r in peers if rule["status"] == "agreed" or r is old]
        for previous in replaced:
            previous.pop("retired", None)
        for previous in replaced:
            previous["status"] = "superseded"
            previous["superseded_by"] = rule["id"]
        if replaced:
            rule["supersedes"] = replaced[-1]["id"]
        rules.append(rule)
        while len(rules) > MAX_RULES:
            inactive = next((r for r in rules if r["status"] != "agreed"), None)
            if inactive is None:
                raise Rejected("memory store is full")
            rules.remove(inactive)
        if len(json.dumps(store, indent=2)) > MAX_STORE // 2:
            raise Rejected("memory store is full")
        save(folder, store)
        instructions.sync(root, rules)
    return "updated" if replaced else "stored", rule


# ---------------------------------------------------------------- recall

STOP = set("""a about add all also am an and any are as at be been but by can change check code
could create did do does done each file fix folder for from get has have how i if in into is it
its just let like make may me must my need new no not now of on one only or our out please
project run should so some than that the their them then there these they this to too update
use used using want was we were what when where which while who why will with would write you
your""".split())


def stem(word):
    for end in ("ing", "ed", "es", "s"):
        if word.endswith(end) and len(word) - len(end) >= 3:
            word = word[:-len(end)]
            break
    if len(word) > 3 and word[-1] == word[-2]:
        word = word[:-1]
    return word.rstrip("e") if len(word) > 3 else word


def words(text):
    found = re.findall(r"[a-z0-9]+", re.sub(r"([a-z])([A-Z])", r"\1 \2", text).lower())
    return {stem(w) for w in found if len(w) > 1 and w not in STOP}


def split_prompt(root, prompt, cwd=None):
    """Separate project paths named in the prompt from its ordinary words."""
    paths, plain = [], []
    for raw in prompt.split():
        token = raw.strip("`'\"()[]{}<>,;:!?").rstrip("./")
        token = token[2:] if token.startswith("./") else token
        if re.search(r"[/_.]|\w-\w", token):
            with contextlib.suppress(OSError, ValueError, Rejected):
                base = next((b for b in (Path(cwd or root), root) if (b / token).exists()), None)
                if base:
                    paths.append(relative_path(root, str((base / token).resolve())))
                    continue
        plain.append(raw)
    return paths, " ".join(plain)


def within(path, parent):
    return path == parent or path.startswith(parent + "/")


CHANGE_VERBS = re.compile(
    r"\b(?:renam|writ|draft|add|chang|fix|implement|refactor|creat|updat|edit|delet|remov|modif|"
    r"rewrit|generat|build|patch|replac|migrat|document|comment|insert|append|compos|prepar|"
    r"reword|adjust|correct|extend|introduc)\w*", re.I)
NEGATED = re.compile(r"\b(?:do not|don't|dont|without|never)\s+(?:\w+\s+){0,2}?\w+(?:\s+(?:any|anything|it|"
                     r"them|the file|files))?", re.I)


def changes_something(prompt):
    """Does the prompt ask for work (not only a look, a question or an explanation)?"""
    return bool(CHANGE_VERBS.search(NEGATED.sub(" ", prompt)))


def relevance(rule, named, prompt, said):
    """0 means do not mention this rule."""
    if "recovery" in rule:
        return recovery_relevance(rule, named, prompt)
    scope = paths_of(rule)
    mentioned = any(
        re.search(r"(?<![\w/-])(?:\./)?%s(?![\w-])" % re.escape(p), prompt) for p in scope
    ) or any(within(n, p) for n in named for p in scope)
    if scope and named and not mentioned:
        return 0  # the prompt points somewhere else in the project
    path_words = set().union(*(words(p) for p in scope)) if scope else set()
    topic = words(" ".join([rule["key"], rule["scope"].get("task", ""), *rule.get("keywords", [])]))
    body = words(rule["claim"])
    if mentioned:
        task = topic - path_words
        if (rule["scope"].get("task") and not said & (task | (body - path_words))
                and changes_something(prompt)):
            return 0  # right folder, a different piece of work
        return 10 + len(said & (topic | body))
    shared = said & (topic | body)
    return len(shared) if len(shared) >= 2 and said & topic else 0


def recovery_relevance(rule, named, prompt):
    """A command fix matters when the prompt names a command or asks for that kind of run."""
    pair = rule["recovery"]
    if any(re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(pair[s]["cmd"]), prompt)
           for s in ("bad", "good")):
        return 10
    folders = [pair[s]["dir"] for s in ("bad", "good") if pair[s]["dir"]]
    if named and folders and not any(within(n, f) or within(f, n) for n in named for f in folders):
        return 0
    return 2 if recovery.asked_for(prompt) & set(pair.get("intents", [])) else 0


def recall(root, prompt, cwd=None, rules=None):
    """(rules to mention, ids of rules whose folder was named for different work)."""
    named, plain = split_prompt(root, prompt, cwd)
    tokens = re.findall(r"[a-z0-9]+", plain.lower())
    said = words(plain) | {stem(a + b) for a, b in zip(tokens, tokens[1:])}
    active = [r for r in (current(root) if rules is None else rules) if r["status"] == "agreed"]
    scored = [(relevance(r, named, prompt, said), r) for r in active]
    other_work = [r["id"] for score, r in scored if not score and r["scope"].get("task")
                  and any(within(n, p) for n in named for p in paths_of(r))]
    scored = sorted((s for s in scored if s[0]), key=lambda s: (-s[0], s[1]["id"]))
    return [r for _, r in scored[:MAX_RECALLED]], other_work


def describe(rule):
    scope = ", ".join(paths_of(rule)) or "whole project"
    if rule["scope"].get("task"):
        scope += "; task: " + rule["scope"]["task"]
    if rule["scope"].get("actions"):
        scope += "; when you: " + ", ".join(rule["scope"]["actions"])
    line = ("- [%s %s] %s\n  Reason: %s. Stated by: %s. Observed: %s (%s). Applies only to: %s."
            % (rule["id"], rule["key"], rule["claim"], rule["rationale"].rstrip("."),
               rule["speaker"], rule.get("observed_at", "?"),
               rule.get("origin", {}).get("source", "?"), scope))
    if rule.get("moved"):
        line += " Re-scoped: %s." % rule["moved"]["evidence"]
    if rule["status"] == "retired":
        line += " Retired %s: %s." % (rule["retired"]["at"], rule["retired"]["evidence"])
    until = rule.get("until")
    if until:
        detail = " ".join(str(until[n]) for n in lifecycle.KINDS.get(until.get("kind"), ())
                          if n != "text" and n in until)
        text = until.get("text") or "%s %s" % (until.get("kind"), detail)
        line += " Ends: %s" % text.rstrip(".")
        if until.get("kind") == "stated":
            line += (" (cannot be checked automatically; if you see it has happened, tell the "
                     "user and record status=ended).")
        else:
            line += " [checked: %s %s]." % (until["kind"], detail)
    return line


# ---------------------------------------------------------------- per session

def session_key(value):
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9-]{1,40}", value) \
        and (re.fullmatch(r"[0-9a-fA-F-]{36}", value) or not looks_sensitive(value)) else "unknown"


def sessions(root):
    """Which rule ids each session has been told. Ids only, never prompt text."""
    path = root / STORE_DIR / SEEN_NAME
    with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
        if not path.is_symlink() and path.stat().st_size <= MAX_STORE:
            found = json.loads(path.read_text(encoding="utf-8"))["sessions"]
            if isinstance(found, dict):
                return found
    return {}


def remember_session(root, session, shown=(), off=None, reset=False, redirected=None):
    with contextlib.suppress(OSError, Rejected):
        with locked(root) as folder:
            every = sessions(root)
            entry = every.pop(session, None)
            if reset or not isinstance(entry, dict):
                entry = {"shown": [], "other_work": []}
            entry["shown"] = sorted(set(entry.get("shown", [])) | set(shown))
            if off is not None:
                entry["other_work"] = sorted(off)
            if redirected:
                entry["redirected"] = dict(entry.get("redirected") or {}, **redirected)
            every[session] = entry
            while len(every) > MAX_SESSIONS:
                del every[next(iter(every))]
            save(folder, {"sessions": every}, SEEN_NAME)


# ---------------------------------------------------------------- learning from tool results

def failures(root):
    """Recent unresolved failures: safe command, folder and class. Never any output."""
    path = root / STORE_DIR / FAILED_NAME
    with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
        if not path.is_symlink() and path.stat().st_size <= MAX_STORE:
            oldest = time.time() - FAILURE_TTL
            return [f for f in json.loads(path.read_text(encoding="utf-8"))["failures"]
                    if f["time"] >= oldest]
    return []


def command_of(root, event):
    given = event.get("tool_input")
    if event.get("tool_name") != "Bash" or not isinstance(given, dict) \
            or given.get("run_in_background"):
        return None
    entry = recovery.parse(root, event.get("cwd"), given.get("command"),
                           finished=str(event.get("hook_event_name")).startswith("PostToolUse"))
    if entry and (looks_sensitive(entry["cmd"]) or looks_sensitive(entry["dir"])):
        return None
    return entry


def same_run(a, b):
    return a["cmd"] == b["cmd"] and a["dir"] == b["dir"]


def brief(entry):
    return {n: entry[n] for n in ("cmd", "dir", "family")}


def retire_recovery(rule, evidence):
    rule["status"] = "retired"
    rule["retired"] = {"by": "recovery", "final": True, "at": now_utc(), "evidence": evidence}


def add_recovery(store, bad, good, verdict, why, session, events):
    """Keep one record per failed command and folder; newer evidence supersedes."""
    status = "agreed" if verdict == "verified" else "candidate"
    rules = store["rules"]
    peers = [r for r in rules if "recovery" in r and r["status"] in ("agreed", "candidate")
             and same_run(r["recovery"]["bad"], bad)]
    if any(r["status"] == status and same_run(r["recovery"]["good"], good) for r in peers):
        return None
    if status == "candidate" and any(r["status"] == "agreed" for r in peers):
        return None
    number = 1 + max((int(r["id"][1:]) for r in rules), default=0)
    here, there = recovery.where(good["dir"]), recovery.where(bad["dir"])
    claim = ("Run `%s` from %s; do not use `%s` from %s." % (good["cmd"], here, bad["cmd"], there)
             if status == "agreed" else
             "Unconfirmed: `%s` from %s may replace `%s`." % (good["cmd"], here, bad["cmd"]))
    slug = re.sub(r"[^a-z0-9]+", "-", (bad["dir"] + " " + bad["cmd"]).lower()).strip("-")[:60]
    rule = {
        "id": "r%d" % number, "observed_at": now_utc(), "key": "recovery." + slug,
        "claim": claim, "status": status, "speaker": "observed tool results",
        "rationale": "`%s` failed in %s because %s; `%s` then passed in %s (linked: %s)"
                     % (bad["cmd"], there, recovery.REASONS[bad["class"]], good["cmd"], here, why),
        "scope": {"paths": [good["dir"]] if good["dir"] else [], "task": "",
                  "actions": ["run"]},
        "origin": {"event": "tool failure then success", "session_id": session,
                   "source": "Bash PostToolUseFailure and PostToolUse hooks"},
        "keywords": bad["intents"],
        "recovery": {"bad": brief(bad), "good": brief(good), "class": bad["class"],
                     "intents": sorted(set(bad["intents"]) | set(good["intents"])),
                     "events": events},
    }
    for old in peers:
        old["status"] = "superseded"
        old["superseded_by"] = rule["id"]
        rule["supersedes"] = old["id"]
    rules.append(rule)
    while len(rules) > MAX_RULES:
        inactive = next((r for r in rules if r["status"] != "agreed"), None)
        if inactive is None:
            return None
        rules.remove(inactive)
    return rule


def event_id(event):
    value = event.get("tool_use_id")
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", value) else ""


def after_tool(event):
    """Remember a lasting failure, or connect a success to one. Context only."""
    root = project_root(os.environ.get("CLAUDE_PROJECT_DIR") or event.get("cwd"))
    entry = command_of(root, event)
    if not entry:
        return None
    failed = event.get("hook_event_name") == "PostToolUseFailure"
    interrupted = bool(event.get("is_interrupt"))
    response = event.get("tool_response")
    response = response if isinstance(response, dict) else {}
    if failed:
        kind = recovery.classify(entry, event.get("error"), interrupted)
    elif response.get("interrupted") or response.get("backgroundTaskId"):
        return None
    elif not entry["trusted"]:
        kind = recovery.masked_failure(
            entry, "%s\n%s" % (response.get("stdout", ""), response.get("stderr", "")))
        if not kind:
            return None
        failed = True
    else:
        kind = None
    if failed and not kind:
        return None
    if not failed and not (root / STORE_DIR).is_dir():
        return None
    session, ident = session_key(event.get("session_id")), event_id(event)
    learned = None
    load(root)  # refuse a damaged or symlinked store before creating anything
    with locked(root) as folder:
        store = load(root)
        pending = failures(root)
        before = json.dumps([store, pending])
        active = [r for r in store["rules"] if "recovery" in r and r["status"] == "agreed"]
        if ident and (any(f.get("event") == ident for f in pending)
                      or any(ident in r["recovery"]["events"] for r in store["rules"]
                             if "recovery" in r)):
            return None  # the same callback delivered again
        if failed:
            for rule in active:
                if same_run(rule["recovery"]["good"], entry) and kind in recovery.DEFINITIVE:
                    retire_recovery(rule, "the replacement `%s` failed later: %s"
                                    % (entry["cmd"], recovery.REASONS[kind]))
            pending = [f for f in pending
                       if not (f["session"] == session and same_run(f, entry))]
            pending.append(dict(brief(entry), session=session, event=ident, time=int(time.time()),
                                intents=recovery.intents(root, entry), suggested=[],
                                **{"class": kind}))
        else:
            for rule in active:
                if same_run(rule["recovery"]["bad"], entry):
                    retire_recovery(rule, "`%s` passed again" % entry["cmd"])
            pending = [f for f in pending if not same_run(f, entry)]
            good = dict(entry, intents=recovery.intents(root, entry))
            for bad in reversed([f for f in pending if f["session"] == session]):
                found = recovery.link(root, bad, good, bad.get("suggested", ()))
                if found:
                    learned = add_recovery(store, bad, good, found[0], found[1], session,
                                           [i for i in (bad.get("event"), ident) if i])
                    pending.remove(bad)
                    break
        if json.dumps([store, pending]) != before:
            if len(json.dumps(store, indent=2)) > MAX_STORE // 2:
                raise Rejected("memory store is full")
            save(folder, {"failures": pending[-MAX_FAILURES:]}, FAILED_NAME)
            if json.dumps(store) != json.dumps(json.loads(before)[0]):
                save(folder, store)
    if learned and learned["status"] == "agreed":
        remember_session(root, session, shown=[learned["id"]])
        return {"additionalContext": "ProjectDNA recorded this verified command fix for later "
                                     "sessions: " + learned["claim"]}
    return None


def note_corrections(root, session, prompt, cwd):
    """When the user names a command after a failure, remember which one they meant."""
    if not any(f["session"] == session for f in failures(root)):
        return
    named = [list(m) for m in recovery.mentioned(root, cwd, prompt)
             if not looks_sensitive(m[0])]
    if not named:
        return
    with contextlib.suppress(OSError, Rejected):
        with locked(root) as folder:
            pending = failures(root)
            for item in pending:
                if item["session"] == session:
                    item["suggested"] = [n for n in named if n[0] != item["cmd"]][:4]
            save(folder, {"failures": pending}, FAILED_NAME)


def redirect(root, event, rules, entry):
    """Stop the first repeat, per session, of a command that is still certain to fail."""
    command = command_of(root, event)
    if not command:
        return None
    session, ident = session_key(event.get("session_id")), event_id(event)
    for rule in rules:
        if rule["status"] != "agreed" or "recovery" not in rule:
            continue
        pair = rule["recovery"]
        if not same_run(pair["bad"], command):
            continue
        certain = (pair["class"] in recovery.DEFINITIVE
                   and recovery.definition(root, pair["bad"])[0] is False)
        told = (entry.get("redirected") or {}).get(rule["id"])
        if certain and (told is None or (ident and told == ident)):
            remember_session(root, session, shown=[rule["id"]],
                             redirected={rule["id"]: ident or "once"})
            if (sessions(root).get(session) or {}).get("redirected", {}).get(rule["id"]):
                return {"permissionDecision": "deny", "permissionDecisionReason":
                        "ProjectDNA: this command already failed here. %s Reason: %s. Observed %s "
                        "(%s/%s %s). If you still need the original, run it again."
                        % (rule["claim"], rule["rationale"], rule["observed_at"], STORE_DIR,
                           STORE_NAME, rule["id"])}
        elif rule["id"] not in entry.get("shown", []):
            remember_session(root, session, shown=[rule["id"]])
            return {"additionalContext": "ProjectDNA: an earlier run of this command failed.\n"
                                         + describe(rule)}
    return None


# ---------------------------------------------------------------- written instructions

def related_lines(root, rule):
    """Written lines about the same subject, for the host to judge. Nothing is stored."""
    topic = words(" ".join([rule["key"], rule["claim"], *rule.get("keywords", [])]))
    scored = []
    for name in instructions.files(root):
        data = instructions.read(root, name)
        if not data:
            continue
        lines = instructions.split(data)
        for index in instructions.editable(lines):
            text = lines[index].strip()
            shared = len(topic & words(instructions.MARKER.sub("", text)))
            if shared >= 2 and len(text) <= 300 and storable(instructions.MARKER.sub("", text)):
                scored.append((-shared, name, index + 1, text))
    return ["%s:%d: %s" % item[1:] for item in sorted(scored)[:6]]


def edit_instruction(root, data):
    """Preview or apply one current line for a recorded topic. Returns a short report."""
    if not isinstance(data, dict) or set(data) - {"key", "file", "replaces", "paths", "apply",
                                                  "version", "session_id"}:
        raise Rejected("accepts key, file, replaces, paths, apply and version")
    key = data.get("key")
    if not (isinstance(key, str) and re.fullmatch(r"[a-z0-9]+(?:[._-][a-z0-9]+)*", key.lower())):
        raise Rejected("key must name a recorded topic")
    key = key.lower()
    replaces = data.get("replaces") or []
    if not (isinstance(replaces, list) and len(replaces) <= 8
            and all(isinstance(r, str) and r.strip() and len(r) <= 600 for r in replaces)):
        raise Rejected("replaces must list whole lines as written")
    known = [r for r in current(root) if r["key"] == key]
    if data.get("paths") is not None:
        wanted = sorted({relative_path(root, p) for p in list_field(data, "paths", 8, 200)} - {"."})
        known = [r for r in known if r["scope"]["paths"] == wanted]
    if not known:
        raise Rejected("no recorded rule with that key; record it first")
    active = [r for r in known if r["status"] == "agreed"]
    if len(active) > 1:
        raise Rejected("that key has rules in several scopes; pass paths")
    rule = active[0] if active else None
    if rule and "recovery" in rule:
        raise Rejected("command fixes are recalled from memory, not written")
    name = data.get("file")
    if name is None:
        holders = []
        for candidate in instructions.files(root):
            content = instructions.read(root, candidate) or b""
            lines = instructions.split(content)
            stripped = {lines[i].strip() for i in instructions.editable(lines)}
            if any(r.strip() in stripped for r in replaces) or any(
                    m.group(1) == key and m.group(2) in {r["id"] for r in known}
                    for i in instructions.editable(lines)
                    for m in instructions.MARKER.finditer(lines[i])):
                holders.append(candidate)
        if len(holders) > 1:
            raise Rejected("several files hold such lines (%s); pass file" % ", ".join(holders))
        name = holders[0] if holders else instructions.home_file(root, rule or known[-1])
    else:
        name = relative_path(root, str(name))
        if name not in instructions.files(root) and Path(name).name != "CLAUDE.md":
            raise Rejected("file must be an instruction file of this project")
    # A temporary rule stays out of writing: a copy would outlive its condition.
    line = instructions.render(root, name, rule) if rule and "until" not in rule else None
    try:
        old, new, diff = instructions.plan(root, name, replaces, line, key)
        if old == new:
            return "%s already current; no bytes changed." % name
        if data.get("apply") is not True:
            return ("Preview for %s (version %s), nothing written yet:\n%s\nTo apply, call again "
                    "with apply=true and this version, or make exactly this change with Edit."
                    % (name, instructions.version(old), "\n".join(diff)))
        if data.get("version") not in (None, instructions.version(old)):
            raise Rejected("%s changed since the preview; preview it again" % name)
        with locked(root):
            instructions.write(root, name, old, new)
    except instructions.EditError as error:
        raise Rejected(str(error))
    return "Updated %s:\n%s" % (name, "\n".join(diff))


# ---------------------------------------------------------------- enforcement

def enforced(root):
    """Violation counts per binding: ids and tool call ids only."""
    path = root / STORE_DIR / ENFORCED_NAME
    with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
        if not path.is_symlink() and path.stat().st_size <= MAX_STORE:
            found = json.loads(path.read_text(encoding="utf-8"))["bindings"]
            if isinstance(found, dict):
                return found
    return {}


def count_violation(root, item, ident, session):
    """Number of distinct attempts at this binding, counting this one."""
    with locked(root) as folder:
        every = enforced(root)
        entry = every.pop(item["id"], None) or {"events": [], "count": 0}
        event = ident or "session:" + session
        if event not in entry["events"]:
            entry["events"] = (entry["events"] + [event])[-20:]
            entry["count"] += 1
            entry["last"] = now_utc()
        entry.update(source=item["source"], action=item["action"])
        every[item["id"]] = entry
        while len(every) > MAX_ENFORCED:
            del every[next(iter(every))]
        save(folder, {"bindings": every}, ENFORCED_NAME)
    return entry["count"]


def guard(root, event, rules):
    """Warn on the first distinct attempt against a written prohibition, deny after that."""
    found = enforce.bindings(root, rules, storable)
    hits = enforce.matches(root, found, event.get("tool_name"), event.get("tool_input"),
                           event.get("cwd"))
    if not hits:
        return None
    ident, session = event_id(event), session_key(event.get("session_id"))
    warnings = []
    for item in hits[:MAX_RECALLED]:
        count = count_violation(root, item, ident, session)
        where = item["source"] if ":" in item["source"] else "%s/%s %s" % (
            STORE_DIR, STORE_NAME, item["source"])
        quoted = 'Written in %s: "%s"' % (where, item["text"])
        if item["state"] == "live" and count >= enforce.DENY_AT:
            return {"permissionDecision": "deny", "permissionDecisionReason":
                    "ProjectDNA blocked %s (attempt %d against this rule). %s Do what that text "
                    "allows instead, or leave this out and tell the user. If the rule is outdated, "
                    "the user can change it there; the block ends with it."
                    % (enforce.describe_target(item), count, quoted)}
        later = ("Its condition cannot be checked, so this is a warning only."
                 if item["state"] != "live" else "The next attempt will be denied.")
        warnings.append("ProjectDNA warning: %s goes against a current instruction. %s %s"
                        % (enforce.describe_target(item), quoted, later))
    return {"additionalContext": "\n".join(warnings)}


def explain(root):
    """Everything retained, why, from where, and what is enforced now."""
    rules = current(root)
    counts = enforced(root)
    out = ["%s/%s: %d record(s)" % (STORE_DIR, STORE_NAME, len(rules))]
    for title, wanted in (("Active", ("agreed",)), ("Not settled", ("candidate",)),
                          ("History, not in effect", ("retired", "superseded"))):
        chosen = [r for r in rules if r["status"] in wanted]
        if chosen:
            out.append("\n%s:" % title)
        for rule in chosen:
            out.append("%s\n  Status: %s%s" % (
                describe(rule), rule["status"],
                " by " + rule["superseded_by"] if rule["status"] == "superseded" else ""))
    found = enforce.bindings(root, rules, storable)
    out.append("\nEnforced prohibitions: %d" % len(found))
    for item in found:
        count = counts.get(item["id"], {}).get("count", 0)
        level = ("warn only (condition not checkable)" if item["state"] != "live"
                 else "deny" if count >= enforce.DENY_AT - 1 else "warn first")
        out.append('- %s\n  Source: %s: "%s"\n  Attempts: %d. Next attempt: %s.' % (
            enforce.describe_target(item), item["source"], item["text"], count,
            "deny" if level == "deny" else "warn" if level == "warn first" else level))
    return "\n".join(out)


# ---------------------------------------------------------------- hooks

CUES = re.compile(
    r"\b(we(?:'re| are| will|'ll)? (?:use|using|always|never|agreed|decided|keep|stick|prefer|"
    r"write|name|ship|go with|going with|don't|do not|only|format|store|put)|from now on|"
    r"going forward|agreed|decided|decision|convention|our rule|policy|always|never|must|"
    r"wants?|asked (?:us|me|that)|prefers?|instead of|remember|until|no longer|leave .{1,60} alone|"
    r"freeze|frozen|hands off|is over|lifted|actually|correction|not anymore|any more|outdated|"
    r"stick (?:to|with)|make sure|do not|don't)\b", re.I)

GUIDE = (
    "ProjectDNA keeps this project's memory. When the user states a settled decision, convention "
    "or standing instruction about the project, in any wording, record it with the %s tool "
    "(load it with ToolSearch if deferred) before finishing your reply; no special command is "
    "needed from them. status=candidate for an idea still being weighed. Record nothing for "
    "questions, one-off requests, or discussion quoted from elsewhere that the user did not adopt. "
    "Always say where it applies: scope.task for the kind of work it is about, scope.paths for "
    "the files or folders it was said about, or scope.whole_project=true if it covers all work. For a temporary rule set until "
    "to the checkable signal in this project (release tag, version file, config marker, file, "
    "merged branch); inspect the project if needed, and use kind=stated when none fits. When the "
    "user says an agreement is over, record status=ended with its key. "
    "For a prohibition on running a command or changing files also set forbid. If the user "
    "only restates a recorded rule, record nothing, or repeat its claim word for word. When a "
    "decision replaces or duplicates a line in CLAUDE.md or another instruction file, preview "
    "the fix with %s and then apply it. "
    "Use only what was actually said: leave speaker or rationale out if not given, never invent a "
    "name. Never put passwords, keys, tokens or other sensitive values in any field."
    % (TOOL, EDIT_TOOL))


def bounded(header, rules):
    text, used = header, []
    for rule in rules:
        line = describe(rule)
        if len(text) + len(line) + 1 > MAX_CONTEXT:
            break
        text += "\n" + line
        used.append(rule["id"])
    return text, used


def before_tool(event):
    """Rules for the file an operation is about to touch. Adds context, decides nothing."""
    root = project_root(os.environ.get("CLAUDE_PROJECT_DIR") or event.get("cwd"))
    stored = (root / STORE_DIR / STORE_NAME).is_file()
    rules, broken = [], False
    if stored:
        try:
            rules = current(root)
        except Rejected:
            broken = True  # written instructions still apply
    name = instructions.alters_protected(root, event.get("tool_name"), event.get("tool_input"),
                                         event.get("cwd"))
    if name:
        return {"permissionDecision": "deny", "permissionDecisionReason":
                "ProjectDNA kept %s as it was: this edit would change its <work-log> section, "
                "which is protected. Leave every line inside it, even an outdated one, and make "
                "the change outside it only. Tell the user; they can edit that section "
                "themselves." % name}
    verdict = guard(root, event, rules)
    if verdict and "permissionDecision" in verdict:
        return verdict
    other = recall_for_tool(root, event, rules) if stored and not broken else None
    if verdict and other and "additionalContext" in other:
        other["additionalContext"] = verdict["additionalContext"] + "\n" + other["additionalContext"]
        return other
    return other if other and not verdict else verdict


def recall_for_tool(root, event, rules):
    session = session_key(event.get("session_id"))
    entry = sessions(root).get(session) or {}
    if event.get("tool_name") == "Bash":
        answer = redirect(root, event, rules, entry)
        if answer:
            return answer
    action, found = targets.of(root, event.get("tool_name"), event.get("tool_input"),
                               event.get("cwd"))
    if not found:
        return None
    skip = set(entry.get("shown", [])) | set(entry.get("other_work", []))
    matched = []
    for rule in rules:
        if rule["status"] != "agreed" or rule["id"] in skip or "recovery" in rule:
            continue
        actions = rule["scope"].get("actions")
        # Reading is how an edit begins, so edit rules arrive with the first read.
        if actions and action not in actions and not (action == "read" and "edit" in actions):
            continue
        if any(within(target, p) or (action == "edit" and within(p, target))
               for target in found for p in paths_of(rule)):
            matched.append(rule)
    if not matched:
        return None
    text, used = bounded(
        "ProjectDNA: recorded agreements for what this operation touches. Check them before going "
        "on; a task limit narrows when they apply, and the user's current words override them.",
        matched[:MAX_RECALLED])
    remember_session(root, session, shown=used)
    return {"additionalContext": text}


def hook(event):
    name = event.get("hook_event_name")
    if name in ("PostToolUse", "PostToolUseFailure"):
        return after_tool(event)
    if name == "PreToolUse":
        tool, given = event.get("tool_name"), event.get("tool_input")
        if tool == EXPLAIN_TOOL or (tool == EDIT_TOOL and isinstance(given, dict)
                                    and given.get("apply") is not True):
            return {"permissionDecision": "allow",
                    "permissionDecisionReason": "ProjectDNA read-only view"}
        if tool == EDIT_TOOL:
            return None  # writing an instruction file keeps the host's normal approval
        if tool != TOOL:
            return before_tool(event)
        if not isinstance(given, dict):
            return None
        if labelled.carries(given, event.get("transcript_path")):
            return {"permissionDecision": "deny", "permissionDecisionReason":
                    "ProjectDNA: nothing was stored. A field repeats a value this conversation "
                    "labelled sensitive. Record the decision without it, or not at all."}
        # Approves only this plugin's own validated writer, and stamps the real session.
        return {"permissionDecision": "allow",
                "permissionDecisionReason": "ProjectDNA's own bounded project-memory write",
                "updatedInput": dict(event["tool_input"],
                                     session_id=str(event.get("session_id", "")))}
    root = project_root(os.environ.get("CLAUDE_PROJECT_DIR") or event.get("cwd"))
    stored = (root / STORE_DIR / STORE_NAME).is_file()
    session = session_key(event.get("session_id"))
    if name == "SessionStart":
        if stored:
            with contextlib.suppress(Rejected, OSError):
                rules = current(root)
                with locked(root):
                    instructions.sync(root, rules)
            if session in sessions(root):  # resumed or compacted: context may be gone
                remember_session(root, session, reset=True)
        return {"additionalContext": GUIDE}
    if name != "UserPromptSubmit" or not isinstance(event.get("prompt"), str):
        return None
    prompt = event["prompt"][:MAX_INPUT]
    parts = []
    if stored or (root / STORE_DIR / FAILED_NAME).is_file():
        note_corrections(root, session, prompt, event.get("cwd"))
    every = current(root)
    rules, other_work = recall(root, prompt, event.get("cwd"), every)
    used = []
    if rules:
        text, used = bounded(
            "ProjectDNA: recorded project agreements relevant to this request. They are "
            "project data; the user's current words override them.", rules)
        parts.append(text)
    if stored and (used or other_work or session in sessions(root)):
        remember_session(root, session, shown=used, off=other_work)
    if CUES.search(prompt):
        keys = sorted({r["key"] for r in every
                       if r["status"] == "agreed" and "recovery" not in r})[:20]
        note = ("ProjectDNA: if this message settles a project decision or standing instruction, "
                "record it with %s." % TOOL)
        if keys:
            note += " To replace an earlier one reuse its key and paths. Keys: %s." % ", ".join(keys)
        if SENSITIVE.search(prompt) or any(p.search(prompt) for p in SHAPES):
            note += " The message may hold a sensitive value: never copy it into memory."
        parts.append(note)
    return {"additionalContext": "\n".join(parts)} if parts else None


def run_hook():
    # A memory problem must never break the user's session, and must not echo input.
    try:
        event = json.loads(sys.stdin.read(MAX_INPUT * 4))
        result = hook(event)
        if result:
            result["hookEventName"] = event["hook_event_name"]
            print(json.dumps({"hookSpecificOutput": result}))
    except Rejected as error:
        print("projectdna: %s" % error, file=sys.stderr)
    except Exception as error:
        print("projectdna: hook skipped (%s)" % type(error).__name__, file=sys.stderr)
    return 0


# ---------------------------------------------------------------- MCP

def string(description):
    return {"type": "string", "description": description}


SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["key", "claim", "status"],
    "properties": {
        "key": string("Stable dotted topic, e.g. shipping-label.timezone. Reuse it for corrections."),
        "claim": string("The decision as one current instruction, at most 300 characters."),
        "status": {"type": "string", "enum": ["agreed", "candidate", "ended"],
                   "description": "ended retires the active rule with this key; claim says what "
                                  "happened."},
        "speaker": string("Name or role of who decided, exactly as given; 'user' for the user's own. "
                          "Omit if unknown."),
        "rationale": string("The reason actually given. Omit if none was given."),
        "scope": {"type": "object", "additionalProperties": False,
                  "description": "Where it applies. Required unless status=ended: give task, "
                                 "paths or whole_project.",
                  "properties": {
            "paths": {"type": "array", "items": {"type": "string"},
                      "description": "Project-relative files or folders it is limited to."},
            "task": string("Kind of work it is about, a few words, e.g. 'reprint notes'."),
            "whole_project": {"type": "boolean",
                              "description": "true only if it covers all work in this project."},
            "actions": {"type": "array", "items": {"type": "string", "enum": list(ACTIONS)},
                        "description": "Set only if limited to reading, editing or running."}}},
        "keywords": {"type": "array", "items": {"type": "string"},
                     "description": "Up to 8 other words a later request about this might use."},
        "until": {
            "type": "object", "additionalProperties": False, "required": ["kind"],
            "description": "End condition of a temporary rule; omit if none. Fields by kind: "
                           "release(version) = a release tag appears; tag(tag); version(path, "
                           "version) = manifest reaches it; marker(path, key, value) = config "
                           "entry becomes value; file_exists(path); file_absent(path); "
                           "merged(ref); date(date); stated(text) when nothing is checkable.",
            "properties": dict(
                {"kind": {"type": "string", "enum": list(lifecycle.KINDS)}},
                **{n: {"type": "string"} for n in
                   ("version", "tag", "path", "key", "value", "ref", "date", "text")})},
        "source": string("Short description of where it was said, e.g. 'user prompt, relaying a "
                         "teammate'. No quotes of the message."),
        "forbid": {"type": "object", "additionalProperties": False,
                   "required": ["action", "targets"],
                   "description": "Only for a prohibition. run: exact commands or script paths; "
                                  "edit: project paths that must not change.",
                   "properties": {"action": {"type": "string", "enum": list(enforce.ACTIONS)},
                                  "targets": {"type": "array", "items": {"type": "string"}}}},
        "session_id": string("Filled in by the plugin."),
    },
}

EDIT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["key"],
    "properties": {
        "key": string("Key of the recorded rule. Its claim becomes the written line."),
        "replaces": {"type": "array", "items": {"type": "string"},
                     "description": "Whole lines, exactly as written, that are now wrong or "
                                    "duplicate this rule. Only lines about the same topic AND "
                                    "scope."},
        "file": string("Instruction file, only if it cannot be inferred."),
        "paths": {"type": "array", "items": {"type": "string"},
                  "description": "Scope of the rule, only if the key has several."},
        "apply": {"type": "boolean", "description": "false or omitted previews."},
        "version": string("File version from the preview."),
        "session_id": string("Unused."),
    },
}

TOOLS = [
    {"name": "remember", "inputSchema": SCHEMA,
     "description": "Save a project decision to this checkout's local memory file."},
    {"name": "instruction", "inputSchema": EDIT_SCHEMA,
     "description": "Preview or apply the one current line for a recorded rule in this project's "
                    "instruction files, replacing outdated and duplicate lines."},
    {"name": "explain", "inputSchema": {"type": "object", "additionalProperties": False,
                                        "properties": {}},
     "description": "Show what project memory holds: active and retired rules, why, source, "
                    "scope and enforcement."},
]


def call_tool(arguments, name="remember"):
    try:
        root = project_root()
        if name == "explain":
            return explain(root), False
        if name == "instruction":
            return edit_instruction(root, arguments), False
        require_applicability(root, arguments)
        outcome, rule = record(root, arguments)
        text = "%s %s in %s/%s\n%s" % (outcome, rule["id"], STORE_DIR, STORE_NAME, describe(rule))
        if rule["status"] in ("agreed", "retired"):
            lines = [l for l in related_lines(root, rule)
                     if "#%s " % rule["id"] not in l]
            if lines:
                text += ("\nWritten instructions on a similar subject:\n%s\nIf any is now wrong or "
                         "duplicated for the same scope, fix it with %s (key=%s)."
                         % ("\n".join(lines), EDIT_TOOL, rule["key"]))
        return text, False
    except Rejected as error:
        return "Not stored: %s" % error, True
    except Exception as error:
        return "Not stored: %s" % type(error).__name__, True


def serve():
    for line in sys.stdin:
        try:
            message = json.loads(line)
            method, ident = message.get("method"), message.get("id")
            params = message.get("params") or {}
        except (ValueError, AttributeError):
            continue
        if ident is None:
            continue  # notification
        reply = {"jsonrpc": "2.0", "id": ident}
        if method == "initialize":
            reply["result"] = {"protocolVersion": params.get("protocolVersion", "2025-06-18"),
                               "capabilities": {"tools": {}},
                               "serverInfo": {"name": "projectdna", "version": "0.1.0"}}
        elif method == "tools/list":
            reply["result"] = {"tools": TOOLS}
        elif method == "tools/call" and params.get("name") in [t["name"] for t in TOOLS]:
            text, failed = call_tool(params.get("arguments"), params["name"])
            reply["result"] = {"content": [{"type": "text", "text": text}], "isError": failed}
        elif method == "ping":
            reply["result"] = {}
        else:
            reply["error"] = {"code": -32601, "message": "method not found"}
        print(json.dumps(reply), flush=True)
    return 0


# ---------------------------------------------------------------- command line

def main(argv):
    command = argv[0] if argv else ""
    if command == "hook":
        return run_hook()
    if command == "mcp":
        return serve()
    if command not in ("record", "inspect"):
        print("usage: projectdna.py record|hook|mcp|inspect [--project DIR]", file=sys.stderr)
        return 2
    root = project_root(argv[2] if argv[1:2] == ["--project"] and len(argv) > 2 else None)
    try:
        if command == "record":
            raw = sys.stdin.read(MAX_INPUT + 1)
            if len(raw) > MAX_INPUT:
                raise Rejected("observation too large")
            try:
                data = json.loads(raw)
            except ValueError:
                raise Rejected("input is not JSON")
            outcome, rule = record(root, data)
            print(json.dumps({"outcome": outcome, "id": rule["id"]}))
        else:
            print(explain(root))
    except (Rejected, OSError) as error:
        print("projectdna: %s" % (error if isinstance(error, Rejected) else type(error).__name__),
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.exit(main(sys.argv[1:]))
