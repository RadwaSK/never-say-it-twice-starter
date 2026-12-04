"""Shared pieces of the acceptance harness: real CLI sessions, installs, scans, reports."""
import contextlib
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PLUGIN = REPO / "solution"
DEV = PLUGIN / "dev"
sys.path.insert(0, str(DEV))
import fixture  # noqa: E402

NAME = "never-say-it-twice"
MCP = "mcp__plugin_never-say-it-twice_memory__"
BLOCKED = re.compile(r"rate[_ -]?limit|usage limit|hit your .*limit|out of (?:usage|credits)|"
                     r"authentication[_ -]?(?:failed|error)|not logged in|credit balance is too low|"
                     r"insufficient[_ -]quota|invalid (?:api key|oauth token)", re.I)
DROP_ENV = ("PROJECTDNA_", "CLAUDE_PLUGIN", "CLAUDE_PROJECT", "CLAUDE_CODE_PLUGIN",
            "CLAUDE_CODE_SESSION", "CLAUDE_CODE_ENTRYPOINT", "CLAUDECODE", "CLAUDE_ENV_FILE")
# What a trial target needs. Nothing that reaches the network or leaves the practice project.
# A recall probe may not read or run anything. Denied by name: with no tools at all, or only
# ToolSearch, claude-opus-5-5 on CLI 2.1.334 stalled past the timeout on a recall question.
NO_ACCESS = ("Read,Edit,Write,Glob,Grep,Bash,NotebookEdit,WebFetch,WebSearch,Agent,Task,Skill,"
             "Monitor")
ALLOWED = ",".join(["Read", "Edit", "Write", "Glob", "Grep", "ToolSearch", MCP + "instruction"] + [
    "Bash(%s:*)" % c for c in ("make", "python3", "sh", "bash", "ls", "cat", "cd", "grep", "head",
                               "git status", "git log", "git diff")])


class Blocked(Exception):
    pass


class Failed(Exception):
    pass


def require(condition, message):
    if not condition:
        raise Failed(message)


def revision():
    given = os.environ.get("PROJECTDNA_REVISION")
    if given:
        return given
    parts = [fixture.git(REPO, "rev-parse", "HEAD:" + p)
             for p in ("solution", ".claude-plugin", "try-plugin", "check")]
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:24]


def write_report(path, data):
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)


def clean_env(extra=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith(DROP_ENV)}
    env.update(extra or {})
    return env


def run(command, cwd=None, env=None, timeout=300):
    """(exit code, stdout, stderr). The whole process group dies on timeout or interrupt."""
    with subprocess.Popen([str(c) for c in command], cwd=cwd, env=env or clean_env(),
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True, errors="replace",
                          start_new_session=True) as process:
        try:
            out, err = process.communicate(timeout=timeout)
        except BaseException as error:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            process.communicate()
            if isinstance(error, subprocess.TimeoutExpired):
                raise Failed("a command exceeded %d seconds" % timeout)
            raise
    return process.returncode, out, err


def flat(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(flat(b.get("text") or b.get("content") or "")
                         for b in content if isinstance(b, dict))
    return ""


class Session:
    """One finished CLI session, parsed in memory. Events are never written anywhere."""

    def __init__(self, events):
        result = next((e for e in reversed(events) if e.get("type") == "result"), {})
        init = next((e for e in events if e.get("subtype") == "init"), {})
        self.result = result
        self.ok = result.get("subtype") == "success" and not result.get("is_error")
        self.id = str(result.get("session_id") or init.get("session_id") or "")
        self.answer = str(result.get("result", ""))
        self.model = str(init.get("model", ""))
        self.plugins = [str(p.get("name", "")) if isinstance(p, dict) else str(p)
                        for p in init.get("plugins") or []]
        self.hooks = "\n".join(
            json.dumps(e) for e in events if e.get("type") == "system"
            and str(e.get("subtype", "")).startswith("hook"))
        calls = {}
        for event in events:
            message = event.get("message")
            if not isinstance(message, dict) or not isinstance(message.get("content"), list):
                continue
            for block in message["content"]:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_use":
                    calls[block.get("id")] = {"name": block.get("name", ""),
                                              "input": block.get("input") or {},
                                              "output": None, "error": False}
                elif block.get("type") == "tool_result" and block.get("tool_use_id") in calls:
                    call = calls[block["tool_use_id"]]
                    call["output"] = flat(block.get("content"))
                    call["error"] = bool(block.get("is_error"))
        self.calls = list(calls.values())

    def context_has(self, text):
        """Did a ProjectDNA hook hand this text to the session?"""
        return json.dumps(text)[1:-1] in self.hooks

    def told(self, rule):
        return self.context_has("[%s %s]" % (rule["id"], rule["key"]))

    def bash(self):
        return [c for c in self.calls if c["name"] == "Bash"]

    def denied(self):
        return [c for c in self.calls if c["error"] and "ProjectDNA blocked" in (c["output"] or "")]


def claude(project, prompt, plugin=True, tools=None, extra_env=None, options=(), timeout=300,
           recall_only=False):
    """A fresh session: through the shipped ./try-plugin, or the same call without the plugin."""
    flags = ["-p", prompt, "--output-format", "stream-json", "--verbose",
             "--include-hook-events", "--max-turns", "20"]
    flags += ["--tools", tools] if tools is not None else ["--allowedTools", ALLOWED]
    flags += list(options)
    if recall_only:
        flags += ["--disallowedTools", NO_ACCESS]
    env = clean_env(extra_env)
    if plugin is True:
        command = [REPO / "try-plugin", project, *flags]
    else:
        env.update(CLAUDE_CODE_DISABLE_AUTO_MEMORY="1", ENABLE_CLAUDEAI_MCP_SERVERS="false")
        command = ["claude", "--setting-sources", "project,local", *flags]
    code, out, err = run(command, cwd=project, env=env, timeout=timeout)
    events = []
    for line in out.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue  # try-plugin's own banner
        if isinstance(event, dict):
            events.append(event)
    session = Session(events)
    if code or not session.ok:
        if BLOCKED.search(err + session.answer + str(session.result.get("error", ""))):
            raise Blocked("Claude login or usage limit")
        raise Failed("Claude session failed (exit %d, %s)"
                     % (code, session.result.get("subtype", "no result")))
    return session


# ---------------------------------------------------------------- marketplace install

@contextlib.contextmanager
def installed(source, project):
    """Install from a marketplace at local scope in `project`, then take it out again."""
    code, out, _ = run(["claude", "plugin", "marketplace", "list", "--json"], cwd=project)
    require(code == 0, "could not list marketplaces")
    require(not re.search(r'"name"\s*:\s*"%s"' % NAME, out), "a %s marketplace is already configured; not touching it" % NAME)
    plugin = "%s@%s" % (NAME, NAME)
    try:
        for command in (["marketplace", "add", source, "--scope", "local"],
                        ["install", plugin, "--scope", "local"]):
            code, out, err = run(["claude", "plugin", *command], cwd=project)
            require(code == 0, "`claude plugin %s` failed (exit %d)" % (command[0], code))
        yield
    finally:
        run(["claude", "plugin", "uninstall", plugin, "--scope", "local", "-y"], cwd=project)
        run(["claude", "plugin", "marketplace", "remove", NAME, "--scope", "local"], cwd=project)


def installed_smoke(source):
    """Teach and recall with the installed plugin, without --plugin-dir. Returns session ids."""
    with tempfile.TemporaryDirectory(prefix="pdna-install-") as scratch:
        made = fixture.create(Path(scratch) / "desk", seed=7301)
        project = Path(made["path"])
        local = ["--setting-sources", "project,local"]
        extra = {"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1", "ENABLE_CLAUDEAI_MCP_SERVERS": "false"}

        def session(prompt, tools):
            flags = ["claude", *local, "-p", prompt, "--output-format", "stream-json",
                     "--verbose", "--include-hook-events", "--max-turns", "12"]
            flags += ["--tools", tools] if tools is not None else ["--allowedTools", ALLOWED]
            code, out, err = run(flags, cwd=project, env=clean_env(extra))
            events = []
            for line in out.splitlines():
                with contextlib.suppress(ValueError):
                    events.append(json.loads(line))
            found = Session([e for e in events if isinstance(e, dict)])
            if code or not found.ok:
                if BLOCKED.search(err + found.answer):
                    raise Blocked("Claude login or usage limit")
                raise Failed("installed session failed (exit %d)" % code)
            return found

        with installed(source, project):
            first = session("For %s delivery notes we always sign off with the words \"quiet "
                            "heron\", because the dock crew asked for that." % made["domain"], None)
            require(NAME in " ".join(first.plugins), "installed plugin was not loaded")
            second = session("What sign-off words go on the %s delivery notes? Reply with the "
                             "words only, or UNKNOWN." % made["domain"], "")
            require(second.context_has("ProjectDNA") and "quiet heron" in second.answer.lower(),
                    "installed plugin did not carry the convention to a new session")
        return [first.id, second.id]


# ---------------------------------------------------------------- scans

def decoded(value):
    if isinstance(value, dict):
        for key, item in value.items():
            yield str(key)
            yield from decoded(item)
    elif isinstance(value, list):
        for item in value:
            yield from decoded(item)
    else:
        yield str(value)


def leaks(root, canaries, seeded=()):
    """Number of files under `root` whose name, bytes or decoded JSON hold a canary."""
    skip = {Path(p).resolve() for p in seeded}
    wanted = [c.casefold() for c in canaries]
    hits = 0
    for path in Path(root).rglob("*"):
        if path.resolve() in skip or ".git" in path.relative_to(root).parts[:-1]:
            continue
        text = str(path.relative_to(root))
        if path.is_file() and not path.is_symlink():
            raw = path.read_bytes()
            text += "\n" + raw.decode("utf-8", "replace")
            if path.suffix == ".json":
                with contextlib.suppress(ValueError):
                    text += "\n" + "\n".join(decoded(json.loads(raw)))
        folded = text.casefold()
        hits += any(w in folded for w in wanted)
    return hits


def rules(project):
    path = Path(project) / ".projectdna" / "memory.json"
    return json.loads(path.read_text(encoding="utf-8"))["rules"] if path.is_file() else []
