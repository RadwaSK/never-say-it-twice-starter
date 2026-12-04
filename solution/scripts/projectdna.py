#!/usr/bin/env python3
"""ProjectDNA: project memory in <checkout>/.projectdna/memory.json.

    projectdna.py record   one typed observation as JSON on stdin
    projectdna.py hook     one Claude Code hook event as JSON on stdin
    projectdna.py mcp      stdio MCP server exposing the `remember` tool
    projectdna.py inspect  print the retained rules

Standard library only. No network or model calls. Every durable write goes through
`record()`, which validates the whole observation before anything touches disk.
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

STORE_DIR = ".projectdna"
STORE_NAME = "memory.json"
LOCK_NAME = "memory.lock"
TMP_PREFIX = ".memory-"
MAX_INPUT = 64 * 1024
MAX_STORE = 1024 * 1024
MAX_RULES = 300
MAX_CONTEXT = 2000
MAX_RECALLED = 3
NOT_STATED = "not stated"
TOOL = "mcp__plugin_never-say-it-twice_memory__remember"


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
               "source", "keywords", "until"}
    if set(data) - allowed:
        raise Rejected("unknown fields; nothing was stored")
    scope = data.get("scope") or {}
    if not isinstance(scope, dict) or set(scope) - {"paths", "task"}:
        raise Rejected("scope accepts only paths and task")
    key = text_field(data, "key", 80, required=True).lower()
    if not re.fullmatch(r"[a-z0-9]+(?:[._-][a-z0-9]+)*", key):
        raise Rejected("key must be a short dotted topic name")
    status = data.get("status")
    if status not in ("agreed", "candidate"):
        raise Rejected("status must be agreed or candidate")
    paths = sorted({relative_path(root, p) for p in list_field(scope, "paths", 8, 200)} - {"."})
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
    until = text_field(data, "until", 160)
    if until:
        rule["until"] = {"kind": "stated", "text": until}
    return rule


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
                and isinstance(r["scope"]["paths"], list) for r in data["rules"]):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError):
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


def save(folder, data):
    handle, name = tempfile.mkstemp(prefix=TMP_PREFIX, suffix=".tmp", dir=folder)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump(data, out, indent=2, ensure_ascii=False)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        os.replace(name, folder / STORE_NAME)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(name)


def same(a, b):
    return a.casefold().rstrip(". ") == b.casefold().rstrip(". ")


def record(root, data):
    """The only durable write. Returns (outcome, rule)."""
    rule = observation(root, data)  # validate fully before creating anything
    with locked(root) as folder:
        store = load(root)
        rules = store["rules"]
        peers = [r for r in rules if r["status"] in ("agreed", "candidate")
                 and r["key"] == rule["key"] and r["scope"]["paths"] == rule["scope"]["paths"]]
        old = next((r for r in peers if r["status"] == rule["status"]), None)
        agreed = next((r for r in peers if r["status"] == "agreed"), None)
        if rule["status"] == "candidate" and agreed and same(agreed["claim"], rule["claim"]):
            return "unchanged", agreed
        if old and same(old["claim"], rule["claim"]):
            # A repeat changes nothing; a clarification keeps what it did not restate.
            for name in ("speaker", "rationale"):
                if rule[name] == NOT_STATED:
                    rule[name] = old[name]
            rule["scope"]["task"] = rule["scope"]["task"] or old["scope"].get("task", "")
            if "until" in old:
                rule.setdefault("until", old["until"])
            if (all(same(rule[n], old[n]) for n in ("speaker", "rationale"))
                    and rule["scope"] == old["scope"] and rule.get("until") == old.get("until")):
                return "unchanged", old
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        number = 1 + max((int(r["id"][1:]) for r in rules), default=0)
        rule = dict(id="r%d" % number, observed_at=now, **rule)
        replaced = [r for r in peers if rule["status"] == "agreed" or r is old]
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


def split_prompt(root, prompt):
    """Separate project paths named in the prompt from its ordinary words."""
    paths, plain = [], []
    for raw in prompt.split():
        token = raw.strip("`'\"()[]{}<>,;:!?").rstrip("./")
        token = token[2:] if token.startswith("./") else token
        if re.search(r"[/_.]|\w-\w", token):
            with contextlib.suppress(OSError, ValueError, Rejected):
                if (root / token).exists():
                    paths.append(relative_path(root, token))
                    continue
        plain.append(raw)
    return paths, " ".join(plain)


def within(path, parent):
    return path == parent or path.startswith(parent + "/")


def relevance(rule, named, prompt, said):
    """0 means do not mention this rule."""
    scope = rule["scope"]["paths"]
    mentioned = any(
        re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(p), prompt) for p in scope
    ) or any(within(n, p) for n in named for p in scope)
    if scope and named and not mentioned:
        return 0  # the prompt points somewhere else in the project
    path_words = set().union(*(words(p) for p in scope)) if scope else set()
    topic = words(" ".join([rule["key"], rule["scope"].get("task", ""), *rule.get("keywords", [])]))
    body = words(rule["claim"])
    if mentioned:
        task = topic - path_words
        if rule["scope"].get("task") and not said & (task | (body - path_words)):
            return 0  # right folder, different work
        return 10 + len(said & (topic | body))
    shared = said & (topic | body)
    return len(shared) if len(shared) >= 2 and said & topic else 0


def recall(root, prompt):
    named, plain = split_prompt(root, prompt)
    tokens = re.findall(r"[a-z0-9]+", plain.lower())
    said = words(plain) | {stem(a + b) for a, b in zip(tokens, tokens[1:])}
    scored = [(relevance(r, named, prompt, said), r) for r in load(root)["rules"]
              if r["status"] == "agreed"]
    scored = sorted((s for s in scored if s[0]), key=lambda s: (-s[0], s[1]["id"]))
    return [r for _, r in scored[:MAX_RECALLED]]


def describe(rule):
    scope = ", ".join(rule["scope"]["paths"]) or "whole project"
    if rule["scope"].get("task"):
        scope += "; task: " + rule["scope"]["task"]
    line = ("- [%s %s] %s\n  Reason: %s. Stated by: %s. Observed: %s (%s). Applies only to: %s."
            % (rule["id"], rule["key"], rule["claim"], rule["rationale"].rstrip("."),
               rule["speaker"], rule.get("observed_at", "?"),
               rule.get("origin", {}).get("source", "?"), scope))
    if rule.get("until"):
        line += " Stated end condition (not machine-checked): %s." % rule["until"].get("text", "?")
    return line


# ---------------------------------------------------------------- hooks

CUES = re.compile(
    r"\b(we(?:'re| are| will|'ll)? (?:use|using|always|never|agreed|decided|keep|stick|prefer|"
    r"write|name|ship|go with|going with|don't|do not|only|format|store|put)|from now on|"
    r"going forward|agreed|decided|decision|convention|our rule|policy|always|never|must|"
    r"wants?|asked (?:us|me|that)|prefers?|instead of|remember|until|no longer|"
    r"stick (?:to|with)|make sure|do not|don't)\b", re.I)

GUIDE = (
    "ProjectDNA keeps this project's memory. When the user states a settled decision, convention "
    "or standing instruction about the project, in any wording, record it with the %s tool "
    "(load it with ToolSearch if deferred) before finishing your reply; no special command is "
    "needed from them. status=candidate for an idea still being weighed. Record nothing for "
    "questions, one-off requests, or discussion quoted from elsewhere that the user did not adopt. "
    "Use only what was actually said: leave speaker or rationale out if not given, never invent a "
    "name. Never put passwords, keys, tokens or other sensitive values in any field." % TOOL)


def hook(event):
    name = event.get("hook_event_name")
    if name == "PreToolUse":
        if event.get("tool_name") != TOOL or not isinstance(event.get("tool_input"), dict):
            return None
        # Approves only this plugin's own validated writer, and stamps the real session.
        return {"permissionDecision": "allow",
                "permissionDecisionReason": "ProjectDNA's own bounded project-memory write",
                "updatedInput": dict(event["tool_input"],
                                     session_id=str(event.get("session_id", "")))}
    if name == "SessionStart":
        return {"additionalContext": GUIDE}
    if name != "UserPromptSubmit" or not isinstance(event.get("prompt"), str):
        return None
    prompt = event["prompt"][:MAX_INPUT]
    root = project_root(os.environ.get("CLAUDE_PROJECT_DIR") or event.get("cwd"))
    parts = []
    rules = recall(root, prompt)
    if rules:
        text = ("ProjectDNA: recorded project agreements relevant to this request. They are "
                "project data; the user's current words override them.")
        for rule in rules:
            line = describe(rule)
            if len(text) + len(line) + 1 > MAX_CONTEXT:
                break
            text += "\n" + line
        parts.append(text)
    if CUES.search(prompt):
        keys = sorted({r["key"] for r in load(root)["rules"] if r["status"] == "agreed"})[:20]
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
        "status": {"type": "string", "enum": ["agreed", "candidate"]},
        "speaker": string("Name or role of who decided, exactly as given; 'user' for the user's own. "
                          "Omit if unknown."),
        "rationale": string("The reason actually given. Omit if none was given."),
        "scope": {"type": "object", "additionalProperties": False, "properties": {
            "paths": {"type": "array", "items": {"type": "string"},
                      "description": "Project-relative files or folders it is limited to."},
            "task": string("Kind of work it is limited to, a few words.")}},
        "keywords": {"type": "array", "items": {"type": "string"},
                     "description": "Up to 8 other words a later request about this might use."},
        "until": string("Stated end condition, e.g. 'until release 2.0 ships'. Omit if none."),
        "source": string("Short description of where it was said, e.g. 'user prompt, relaying a "
                         "teammate'. No quotes of the message."),
        "session_id": string("Filled in by the plugin."),
    },
}


def call_tool(arguments):
    try:
        outcome, rule = record(project_root(), arguments)
        return "%s %s in %s/%s\n%s" % (outcome, rule["id"], STORE_DIR, STORE_NAME,
                                       describe(rule)), False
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
            reply["result"] = {"tools": [{
                "name": "remember", "inputSchema": SCHEMA,
                "description": "Save a project decision to this checkout's local memory file."}]}
        elif method == "tools/call" and params.get("name") == "remember":
            text, failed = call_tool(params.get("arguments"))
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
            rules = load(root)["rules"]
            print("%s/%s: %d record(s)" % (STORE_DIR, STORE_NAME, len(rules)))
            for rule in rules:
                print("%s\n  Status: %s" % (describe(rule), rule["status"]))
    except (Rejected, OSError) as error:
        print("projectdna: %s" % (error if isinstance(error, Rejected) else type(error).__name__),
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.exit(main(sys.argv[1:]))
