"""Written prohibitions bound to two action types: running a command, or changing a path.

A binding exists only while its source is current: a line in an instruction file, or an agreed
memory record with `forbid`. Anything not understood binds nothing. A prohibition with a
condition we cannot check only warns. Reading, searching and mentioning never match.
"""
import fnmatch
import hashlib
import re
import shlex
from pathlib import Path

import instructions
import lifecycle
import targets

DENY_AT = 2  # first distinct attempt warns, the next one is denied
MAX_BINDINGS = 60
ACTIONS = ("run", "edit")

RUN_VERBS = r"run|running|execute|executing|invoke|invoking|call|calling|use|using|launch"
EDIT_VERBS = (r"edit|editing|modify|modifying|change|changing|touch|touching|write(?: to| into)?|"
              r"delete|deleting|remove|removing|update|updating|overwrite|rewrite|alter|"
              r"regenerate|patch")
NEG = r"(?:do not|don't|don’t|never|must not|mustn't|should not|shouldn't|may not|cannot|can't)"
ADVERBS = r"(?:(?:ever|directly|manually|hand[- ]?|by hand|under any circumstances)\s*)*"
ACTIVE = re.compile(r"(?:\b%s\s+%s|\b(?:avoid)\s+|\b(?:instead of|rather than)\s+%s)"
                    r"(?P<verb>%s|%s)\b" % (NEG, ADVERBS, ADVERBS, RUN_VERBS, EDIT_VERBS), re.I)
PASSIVE = re.compile(r"\b%s\s+be\s+%s(?:hand[- ]?)?(?P<verb>edited|modified|changed|touched|"
                     r"updated|deleted|removed|overwritten|run|executed|invoked|called)\b"
                     % (NEG, ADVERBS), re.I)
LEAVE = re.compile(r"\b(?:leave|keep your hands off|hands off)\b(?P<what>.*?)(?:\balone\b|"
                   r"\buntouched\b|\bas is\b|$)", re.I)
FROZEN = re.compile(r"\b(?:is|are|stays?|remains?)\s+(?:frozen|read[- ]only|off[- ]limits)\b", re.I)
STOP_AT = re.compile(r";|\.(?:\s|$)|,\s|\s[—–-]\s|\(|:\s|\s(?:but|because|since|as it|use|run|"
                     r"instead|unless|until|without|except|if|when|while|after|before)\b", re.I)
HEDGE = re.compile(r"\b(?:unless|without|except|if|when|while|after|before)\b", re.I)
UNTIL = re.compile(r"\buntil\b(?P<what>[^;,()]*)", re.I)
RELEASE = re.compile(r"\b(?:v|release |version )(\d+(?:\.\d+)+)\b|\b(\d+\.\d+(?:\.\d+)?) "
                     r"(?:is |has )?(?:released|ships?|shipped|tagged|out)\b", re.I)
SCRIPT = re.compile(r"\.(?:py|sh|bash|js|mjs|ts|rb|pl)$")
INTERPRETERS = re.compile(r"^(?:python\d?(?:\.\d+)?|bash|sh|zsh|node|ruby|perl)$")
WRAPPERS = {"env", "time", "nohup", "command", "exec", "sudo", "nice"}


LEAD = re.compile(r"(?:(?:the|a|an|any|this|that|these|those|our|its|whole|entire|file|files|"
                  r"folder|directory|contents?|anything|everything|code|in|under|inside|of|"
                  r"generated|checked[- ]in|script|command|target|generator|tool|rebuild|"
                  r"rebuilder|build|manually|directly|hand)\b[\s-]*)*", re.I)
TAIL = re.compile(r"(?:\s|[.!*_]|(?:and|or|files?|folder|directory|contents?|by hand|manually|"
                  r"directly|yourself|again|ever|script|command|target|anymore|any more|for now)"
                  r"\b|`[^`]+`|\S*[/.]\S*\w/?)*", re.I)


def about(named):
    """"direct" if the clause is about the path or command itself, "qualified" if it adds
    limits we do not understand, None if it is about something else inside it."""
    first = re.search(r"`[^`]+`|[\w*-]*[/.][\w*]\S*|\b[A-Z][A-Z0-9_]+\b", named)
    if not first or not LEAD.fullmatch(named[:first.start()].lstrip(" *_")):
        return None
    rest = named[first.end():]
    return "direct" if TAIL.fullmatch(rest) else "qualified"


# ---------------------------------------------------------------- commands

def segments(command):
    """Simple commands of a shell line, as word lists. Heredoc bodies are data, not commands."""
    kept, waiting = [], None
    for line in command.replace("\\\n", " ").split("\n"):
        if waiting:
            if line.strip() == waiting:
                waiting = None
            continue
        kept.append(line)
        here = re.search(r"(?<!<)<<-?\s*['\"]?([A-Za-z_]\w*)", line)
        if here:
            waiting = here.group(1)
    try:
        lexer = shlex.shlex(" ; ".join(kept), posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        tokens = list(lexer)[:400]
    except ValueError:
        return []
    found = [[]]
    for token in tokens:
        if token and set(token) <= set("();&|"):
            found.append([])
        else:
            found[-1].append(token)
    return [s for s in found if s]


def strip_prefix(words):
    while words and (re.match(r"[A-Za-z_]\w*=", words[0]) or words[0] in WRAPPERS):
        words = words[1:]
    return words


def identity(root, base, words):
    """What one simple command executes, comparable across spellings."""
    words = strip_prefix(words)
    if not words:
        return None
    name, rest = Path(words[0]).name, words[1:]
    if INTERPRETERS.match(name):
        index = 0
        while index < len(rest) and rest[index].startswith("-"):
            if rest[index] == "-m" and index + 1 < len(rest):
                module = rest[index + 1].replace(".", "/") + ".py"
                found = targets.relative(root, base, module)
                return ("script", found) if found and (base / module).is_file() \
                    else ("words", "python", "-m", *rest[index + 1:])
            if rest[index] in ("-c", "-n", "--check"):
                return None
            index += 1
        if index < len(rest):
            found = targets.relative(root, base, rest[index])
            return ("script", found) if found else None
        return None
    if "/" in words[0] or SCRIPT.search(words[0]):
        found = targets.relative(root, base, words[0])
        if found and (base / words[0]).is_file():
            return ("script", found)
    if name in ("make", "just"):
        goals, index = [], 0
        while index < len(rest):
            if rest[index] in ("-C", "--directory") and index + 1 < len(rest):
                base, index = base / rest[index + 1], index + 2
                continue
            if rest[index] in ("-n", "--dry-run", "-q", "--question"):
                return None
            if not rest[index].startswith("-") and "=" not in rest[index]:
                goals.append(rest[index])
            index += 1
        return (name, targets.relative(root, base, ".") or ".", *goals)
    if name in ("npm", "pnpm", "yarn", "bun"):
        rest = [w for w in rest if not w.startswith("-")]
        if rest[:1] in (["run"], ["run-script"]):
            rest = rest[1:]
        return ("npm", targets.relative(root, base, ".") or ".", *rest)
    return ("words", name, *rest)


def runs(root, base, command, depth=0):
    """Identities of everything a command line would execute, following `cd`."""
    found = []
    for words in segments(command):
        words = strip_prefix(words)
        if not words:
            continue
        name = Path(words[0]).name
        if name == "cd" and words[1:]:
            base = base / words[1]
            continue
        if name in ("bash", "sh", "zsh") and "-c" in words[1:] and depth < 2:
            inner = words[words.index("-c") + 1:][:1]
            found += runs(root, base, inner[0], depth + 1) if inner else []
            continue
        one = identity(root, base, words)
        if one:
            found.append(one)
    return found


def writes(root, base, command):
    """Project paths a command line would create, change or delete. Reading is not writing."""
    found = []
    for words in segments(command):
        paths, rest = [], []
        index = 0
        while index < len(words):
            if words[index] in (">", ">>", "&>", ">|"):
                paths += words[index + 1:index + 2]
                index += 2
                continue
            rest.append(words[index])
            index += 1
        rest = strip_prefix(rest)
        if rest:
            name = Path(rest[0]).name
            args = [w for w in rest[1:] if not w.startswith(("-", "<", ">"))]
            if name == "cd" and args:
                base = base / args[0]
                continue
            if name in ("rm", "rmdir", "touch", "truncate", "tee", "mv", "chmod"):
                paths += args
            elif name in ("cp", "ln", "install", "rsync") and len(args) > 1:
                paths.append(args[-1])
            elif name in ("sed", "perl") and any(w.startswith(("-i", "--in-place"))
                                                 or w == "-pi" for w in rest[1:]):
                paths += [a for a in args if (base / a).is_file()]
            elif name == "git" and args[:1] and args[0] in ("rm", "mv", "restore", "checkout"):
                paths += [a for a in args[1:] if (base / a).exists()]
        for path in paths:
            relative = targets.relative(root, base, path)
            if relative:
                found.append(relative)
    return found


# ---------------------------------------------------------------- bindings

def operands(root, folder, action, text):
    """The commands or paths a prohibition names. Backticked first, else existing paths."""
    quoted = re.findall(r"`([^`]+)`", text)
    tokens = quoted or [t.strip("\"'*.,") for t in text.split()]
    bases = [root / folder, root] if folder else [root]
    found = []
    for token in (t.strip() for t in tokens):
        if not token or token.startswith(("-", "~", "$", "<", "http")) or ".." in token:
            continue
        if action == "edit":
            if " " in token or not re.search(r"[/._*-]|^[A-Z]", token) and not quoted:
                continue
            if "*" in token:
                found.append(("glob", folder, token.lstrip("./")))
                continue
            clean = token.rstrip("/")
            base = next((b for b in bases if (b / clean).exists()), None)
            if base is None and quoted and "/" in token:
                base = bases[0]
            if base is not None:
                relative = targets.relative(root, base, clean)
                if relative:
                    found.append(("path", relative))
        else:
            words = token.split()
            existing = next((b for b in bases if (b / words[0]).is_file()), None)
            if len(words) == 1 and existing and (SCRIPT.search(words[0]) or "/" in words[0]):
                found.append(("script", targets.relative(root, existing, words[0])))
            elif quoted and re.match(r"[./\w-]+$", words[0]):
                base = next((b for b in bases
                             if len(words) > 1 and any((b / w).is_file() for w in words[1:])),
                            bases[0])
                one = identity(root, base, words)
                if one and (one[0] != "script" or one[1]):
                    found.append(one)
    return [f for f in found if f[0] == "glob" or all(f)]


def statements(line):
    """(action, text naming the operands) for each prohibition in one written line."""
    codes = []

    def hide(match):
        codes.append(match.group(0))
        return "\x00%d\x00" % (len(codes) - 1)

    def show(text):
        return re.sub("\x00(\\d+)\x00", lambda m: codes[int(m.group(1))], text)

    masked = re.sub(r"`[^`]*`", hide, instructions.BULLET.sub("", line))
    if re.search(r"[\"“][^\"”]*\b(?:never|do not|don't)\b[^\"”]*[\"”]", masked, re.I):
        return []  # a quoted mention is not an instruction

    def clause(start):
        rest = masked[start:]
        stop = STOP_AT.search(rest)
        return show(rest[:stop.start()] if stop else rest)

    found = []
    for match in ACTIVE.finditer(masked):
        verb = match.group("verb").lower()
        action = "run" if re.fullmatch(RUN_VERBS, verb, re.I) else "edit"
        found.append((action, clause(match.end())))
        if re.match(r"use|using", verb):
            found[-1] = ("use", found[-1][1])
    for match in PASSIVE.finditer(masked):
        verb = match.group("verb").lower()
        action = "run" if verb in ("run", "executed", "invoked", "called") else "edit"
        subject = re.split(r"[.;]\s", masked[:match.start()])[-1]
        subject = re.sub(r"\s*\b(?:must|should|may|can|is to|are to)\s*$", "", subject, flags=re.I)
        found.append((action, show(subject)))
    match = LEAVE.search(masked)
    if match and re.search(r"alone|untouched|as is|hands off", match.group(0), re.I):
        found.append(("edit", show(match.group("what"))))
    match = FROZEN.search(masked)
    if match:
        found.append(("edit", show(re.split(r"[.;]\s", masked[:match.start()])[-1])))
    return found


def condition(root, line):
    """"live", "over" or "unsure" for the limits written on a line."""
    until = UNTIL.search(line)
    if until:
        release = RELEASE.search(until.group("what"))
        if not release:
            return "unsure"
        state, _ = lifecycle.check(root, {"kind": "release",
                                          "version": release.group(1) or release.group(2)})
        return {"met": "over", "pending": "live"}.get(state, "unsure")
    return "unsure" if HEDGE.search(re.sub(r"`[^`]*`", "", line)) else "live"


def front_paths(lines):
    """The `paths:` globs of a .claude/rules file, or []."""
    if not lines or lines[0].strip() != "---":
        return []
    found, listing = [], False
    for line in lines[1:]:
        text = line.strip()
        if text == "---":
            break
        if text.startswith("paths:"):
            listing = True
            found += [p for p in text[6:].strip(" []").split(",") if p.strip()]
        elif listing and text.startswith("- "):
            found.append(text[2:])
        else:
            listing = False
    return [p.strip().strip("\"'") for p in found]


def binding(source, text, action, target, state, within_folder="", globs=(), observed=""):
    ident = hashlib.sha256(("%s|%s|%s|%s" % (source.split(":")[0], text, action, target))
                           .encode("utf-8")).hexdigest()[:16]
    return {"id": ident, "source": source, "text": text, "action": action, "target": target,
            "state": state, "folder": within_folder, "globs": list(globs), "observed": observed}


def written(root, safe):
    found = []
    for name in instructions.files(root):
        data = instructions.read(root, name)
        if not data:
            continue
        lines = instructions.split(data)
        folder = instructions.base_of(name)
        globs = front_paths(lines) if name.startswith(".claude/rules/") else []
        for index in instructions.editable(lines):
            text = instructions.MARKER.sub("", lines[index]).strip()
            if len(text) > 400 or not safe(text):
                continue
            for action, named in statements(text):
                kind = "run" if action == "use" else action
                reach = about(named)
                for target in operands(root, folder, kind, named) if reach else ():
                    # "Don't use `pip`" may be about code, not the shell: whole commands only.
                    if action == "use" and target[0] == "words" and len(target) < 3:
                        continue
                    state = condition(root, text)
                    if reach == "qualified" and state == "live":
                        state = "unsure"
                    if state != "over":
                        found.append(binding("%s:%d" % (name, index + 1), text, kind, target,
                                             state, folder, globs))
    return found


def recorded(root, rules, safe):
    found = []
    for rule in rules:
        forbid = rule.get("forbid")
        if rule.get("status") != "agreed" or not isinstance(forbid, dict):
            continue
        until = rule.get("until") or {}
        state = "unsure" if until.get("kind") == "stated" else "live"
        action = forbid.get("action")
        for raw in forbid.get("targets", []):
            if not isinstance(raw, str) or action not in ACTIONS or not safe(raw):
                continue
            if action == "edit":
                target = ("glob", "", raw) if "*" in raw else ("path", raw)
            else:
                words = raw.split()
                script = len(words) == 1 and (root / words[0]).is_file()
                target = ("script", words[0]) if script else identity(root, root, words)
            if target:
                found.append(binding("%s %s" % (rule["id"], rule["key"]), rule["claim"], action,
                                     target, state, observed=rule.get("observed_at", "")))
    return found


def bindings(root, rules, safe):
    """Current prohibitions, written lines first; one per action and target."""
    seen, found = set(), []
    for item in written(root, safe) + recorded(root, rules, safe):
        key = (item["action"], item["target"], item["folder"])
        if key not in seen:
            seen.add(key)
            found.append(item)
    return found[:MAX_BINDINGS]


# ---------------------------------------------------------------- matching

def in_scope(item, path):
    if item["folder"] and not (path == item["folder"] or path.startswith(item["folder"] + "/")):
        return False
    return not item["globs"] or any(
        fnmatch.fnmatch(path, g) or fnmatch.fnmatch(path, g.replace("**/", "")) for g in
        item["globs"])


def path_matches(item, path):
    kind = item["target"][0]
    if not in_scope(item, path):
        return False
    if kind == "path":
        protected = item["target"][1]
        return path == protected or path.startswith(protected + "/")
    pattern = item["target"][2]
    return fnmatch.fnmatch(path, pattern) or fnmatch.fnmatch(Path(path).name, pattern)


def run_matches(item, one):
    want = item["target"]
    if want[0] != one[0]:
        return False
    if want[0] == "script":
        return want[1] == one[1]
    if want[0] in ("make", "just", "npm"):
        goals = want[2:]
        return bool(goals) and want[1] == one[1] and all(g in one[2:] for g in goals)
    return one[:len(want)] == want


def matches(root, found, tool, tool_input, cwd):
    """The current bindings this tool call would break."""
    if not isinstance(tool_input, dict):
        return []
    base = Path(cwd) if isinstance(cwd, str) and cwd else root
    changed, executed = [], []
    if tool == "Bash":
        command = tool_input.get("command")
        if not isinstance(command, str) or len(command) > 8000:
            return []
        changed, executed = writes(root, base, command), runs(root, base, command)
    elif targets.FILE_TOOLS.get(tool) == "edit":
        _, changed = targets.of(root, tool, tool_input, cwd)
    here = targets.relative(root, base, ".") or ""
    result = []
    for item in found:
        if item["action"] == "edit":
            hit = any(path_matches(item, p) for p in changed)
        else:
            hit = any(run_matches(item, one) and in_scope(item, one[1] if one[0] == "script"
                                                          else here or one[1])
                      for one in executed)
        if hit:
            result.append(item)
    return result


def describe_target(item):
    target = item["target"]
    if item["action"] == "edit":
        return "changing `%s`" % target[-1]
    if target[0] == "script":
        return "running `%s` directly" % target[1]
    words = target[2:] if target[0] in ("make", "just", "npm") else target[1:]
    prefix = "" if target[0] == "words" else target[0] + " "
    return "running `%s%s`" % (prefix, " ".join(words))
