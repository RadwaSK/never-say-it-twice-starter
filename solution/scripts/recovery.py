"""What did a Bash command try to do, how did it fail, and does a later success replace it?

Reads the checkout only; projectdna.py does the writing. A command is kept only when every
word of it is understood: runner, targets, existing project paths and a few harmless flags.
Anything else (assignments, free arguments, quoting) means nothing about it is stored.
Output is looked at in memory to name a failure class and is never returned.
"""
import difflib
import json
import re
import shlex
from pathlib import Path

import targets

PYTHON = re.compile(r"python(?:3(?:\.\d+)?)?$")
NAME = re.compile(r"[A-Za-z][\w.:-]{0,60}$")
PATHLIKE = re.compile(r"[\w./-]{1,160}$")
NODE = ("npm", "pnpm", "yarn", "bun")
FLAGS = {"-B", "-v", "-q", "-s", "--silent", "--verbose", "--quiet"}
VERBS = {"cargo": ("test", "build", "check", "clippy", "fmt"), "go": ("test", "build", "vet")}

INTENTS = {
    "test": "test tests testing spec specs check checks verify assure proof inspect audit vet "
            "unittest pytest jest vitest mocha ci",
    "build": "build compile bundle dist package",
    "lint": "lint flake8 ruff eslint clippy pylint",
    "format": "format fmt prettier black",
}
WORD_INTENT = {w: intent for intent, text in INTENTS.items() for w in text.split()}
# What a person says when asking for that kind of run. Deliberately narrower than above.
ASKED = {"test": r"tests?|testing|test suite|unit tests?|verify|checks",
         "build": r"build|compile|bundle",
         "lint": r"lint(?:ing|er)?",
         "format": r"reformat|formatter"}

DEFINITIVE = ("missing-target", "missing-script", "missing-file", "wrong-location")
REASONS = {
    "missing-target": "make has no rule for that target there",
    "missing-script": "the package has no script of that name there",
    "missing-file": "a file or module it names was not found",
    "wrong-location": "that folder has nothing for it to run",
    "unavailable": "it is not available or not supported on this machine",
    "failed": "it exited with an error",
}


def parse(root, cwd, command, finished=False):
    """{"cmd", "dir", "family", "trusted"} or None.

    `finished` marks a post-tool event: its cwd may already be where a leading `cd` went.

    `trusted` is False when the exit status may not be this command's own (pipes, `;`, `||`),
    so a success proves nothing.
    """
    if not isinstance(command, str) or len(command) > 500 or "\n" in command.strip():
        return None
    try:
        lexer = shlex.shlex(command.strip(), posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return None
    if any(c in command for c in "$`\"'\\"):
        return None
    base = Path(cwd) if cwd else root
    if len(tokens) > 3 and tokens[0] == "cd" and tokens[2] == "&&":
        step, tokens = Path(tokens[1]), tokens[3:]
        arrived = (finished and not step.is_absolute() and ".." not in step.parts
                   and step.parts and base.parts[-len(step.parts):] == step.parts
                   and not (base / step).is_dir())
        base = base if arrived else base / step
    trusted, words, index = True, [], 0
    while index < len(tokens):
        token = tokens[index]
        if token == "2" and tokens[index + 1:index + 3] == [">&", "1"]:
            index += 3
        elif token and set(token) <= set("();&|<>"):
            if token in ("<", "<<", "(", ")"):
                return None
            trusted = False
            break
        else:
            words.append(token)
            index += 1
    if not words:
        return None
    try:
        base = base.resolve()
    except (OSError, RuntimeError):
        return None
    if words[0] == "make" and len(words) > 2 and words[1] == "-C":
        base, words = (base / words[2]).resolve(), ["make", *words[3:]]
    if base == root:
        folder = ""
    else:
        folder = targets.relative(root, root, str(base))
        if folder is None:
            return None
    found = understand(base, words)
    if not found:
        return None
    return {"cmd": " ".join(words), "dir": folder, "family": found, "trusted": trusted}


def understand(base, words):
    """The action family, when every word is one this module can vouch for."""
    name, rest = words[0], words[1:]

    def inside(word):
        return bool(PATHLIKE.match(word)) and ".." not in word and not word.startswith(("/", "-"))

    if name in ("make", "just"):
        ok = [w for w in rest if w not in FLAGS]
        return name if ok and all(NAME.match(w) for w in ok) else None
    if name in NODE:
        ok = [w for w in rest if w not in FLAGS and w != "run"]
        return name if len(ok) == 1 and NAME.match(ok[0]) else None
    if name in VERBS:
        return name if rest and rest[0] in VERBS[name] and all(
            w in FLAGS or w == "./..." or inside(w) for w in rest[1:]) else None
    if name == "tox":
        return name if not rest or (len(rest) == 2 and rest[0] == "-e"
                                    and NAME.match(rest[1])) else None
    if PYTHON.match(name):
        while rest and rest[0] in FLAGS:
            rest = rest[1:]
        if rest[:1] == ["-m"] and rest[1:2] in (["unittest"], ["pytest"]):
            args = rest[2:]
            ok = all(w in FLAGS or w in ("discover", "-t", "-p") or w == "test_*.py"
                     or inside(w) for w in args)
            return "python-" + rest[1] if ok else None
        return "python-script" if len(rest) == 1 and rest[0].endswith(".py") \
            and inside(rest[0]) else None
    if name == "pytest":
        return "python-pytest" if all(w in FLAGS or inside(w.split("::")[0]) for w in rest) \
            else None
    if name in ("sh", "bash") and len(rest) == 1 and inside(rest[0]):
        return "script"
    if name.startswith("./") and not rest and inside(name[2:]):
        return "script"
    return None


def operands(command):
    words = command.split()
    return [w for w in words[1:] if not w.startswith("-") and w not in ("run", "discover")]


def read(path):
    try:
        if path.is_file() and path.stat().st_size <= 256 * 1024:
            return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        pass
    return None


def definition(root, entry):
    """(exists, body) of what the command names in the checkout. exists None means unsure."""
    base = root / entry["dir"]
    family, args = entry["family"], operands(entry["cmd"])
    if family == "make":
        text = next((t for t in (read(base / n) for n in ("GNUmakefile", "makefile", "Makefile"))
                     if t is not None), None)
        if text is None:
            return False, ""
        bodies = []
        for target in args:
            found = re.search(r"(?m)^(?:[^\s:#=][^:#=\n]*\s)?%s(?:\s[^:=\n]*)?:(?!=).*\n?((?:\t.*\n?)*)"
                              % re.escape(target), text)
            if not found:
                unsure = re.search(r"(?m)^(?:-?include\s|[^\t#\n]*%[^=\n]*:)", text)
                return (None if unsure else False), ""
            bodies.append(found.group(1))
        return True, " ".join(bodies)
    if family in NODE:
        text = read(base / "package.json")
        if text is None:
            return False, ""
        try:
            scripts = json.loads(text).get("scripts") or {}
            script = [w for w in args if w != "run"][0]
            if script in scripts:
                return True, str(scripts[script])
        except (ValueError, AttributeError, IndexError):
            return None, ""
        return (False if "run" in entry["cmd"].split() or script == "test" else None), ""
    if family in ("python-script", "script"):
        name = args[-1] if args else entry["cmd"]
        return (base / name).is_file(), ""
    if family.startswith("python-"):
        files = [a.split("::")[0] for a in args if "/" in a or a.endswith(".py")]
        return (False, "") if any(not (base / f).exists() for f in files) else (None, "")
    return None, ""


def intents(root, entry):
    """What kind of run this is, from its names and, for make and npm, what it executes."""
    text = entry["cmd"] + " " + definition(root, entry)[1]
    found = {WORD_INTENT[w] for w in re.findall(r"[a-z0-9]+", text.lower()) if w in WORD_INTENT}
    if entry["family"] in ("python-unittest", "python-pytest"):
        found.add("test")
    return sorted(found)


def asked_for(prompt):
    return {i for i, p in ASKED.items() if re.search(r"(?i)\b(?:%s)\b" % p, prompt)}


def classify(entry, output, interrupted=False):
    """Failure class, or None when it says nothing lasting (cancelled or transient)."""
    text = str(output)[:20000]
    if interrupted or re.search(r"(?i)interrupted by user|user (?:rejected|cancell?ed)|"
                                r"doesn't want to (?:proceed|take this action)", text):
        return None
    if re.search(r"(?i)timed? ?out|ECONNRE\w+|ETIMEDOUT|EAI_AGAIN|temporar(?:y|ily) (?:failure|"
                 r"unavailable)|could not resolve host|network is unreachable|connection (?:reset|"
                 r"refused)|\b429\b|resource busy|lock(?:ed)? by another|^Exit code 1(?:3[0-9]|4\d)\b",
                 text):
        return None
    names = operands(entry["cmd"])
    if entry["family"] == "make":
        if any(re.search(r"No rule to make target [`']%s'" % re.escape(n), text) for n in names):
            return "missing-target"
        if re.search(r"No targets specified and no makefile found", text):
            return "wrong-location"
    if entry["family"] in NODE:
        if re.search(r"(?i)missing script|script not found|couldn't find a script", text):
            return "missing-script"
        if re.search(r"(?i)could not read package\.json|couldn't find a package\.json", text):
            return "wrong-location"
    if entry["family"].startswith("python-"):
        if re.search(r"can't open file|file or directory not found", text):
            return "missing-file"
        if any(re.search(r"No module named '?%s" % re.escape(n.split(".")[0]), text)
               for n in names if n not in ("unittest", "pytest")):
            return "missing-file"
        if re.search(r"Start directory is not importable|NO TESTS RAN|(?m:^Ran 0 tests)", text):
            return "wrong-location"
    # A missing script exits 127 on some shells, so look for it before reading 127.
    if entry["family"] == "script" and any(
            re.search(r"%s: (?:No such file or directory|not found)" % re.escape(n), text)
            or re.search(r"[Cc]an't open %s" % re.escape(n), text)
            for n in [*names, entry["cmd"]]):
        return "missing-file"
    if re.search(r"(?i)command not found|not supported|unsupported (?:platform|option|on)|"
                 r"illegal option|^Exit code 127\b", text):
        return "unavailable"
    return "failed"


def masked_failure(entry, output):
    """A pipeline that "succeeded" while its output shows the command could not even start."""
    found = classify(entry, output)
    return found if found in ("missing-target", "missing-script") else None


def related(a, b):
    return a == b or not a or not b or a.startswith(b + "/") or b.startswith(a + "/")


def link(root, bad, good, suggested=()):
    """How `good` (just passed) relates to the failed `bad`: (verdict, reason) or None.

    verdict "verified" may guide later sessions; "candidate" is only kept for a person to see.
    """
    if bad["cmd"] == good["cmd"] and bad["dir"] == good["dir"]:
        return None
    if definition(root, good)[0] is False:
        return None
    if [good["cmd"], good["dir"]] in [list(s) for s in suggested] \
            or [good["cmd"], None] in [list(s) for s in suggested]:
        return "verified", "the user named it as the correction"
    if bad["class"] not in DEFINITIVE and bad["class"] != "unavailable":
        return None
    if bad["cmd"] == good["cmd"]:
        return ("verified", "the same command passed from another folder") \
            if bad["class"] != "unavailable" else None
    shared = set(bad["intents"]) & set(intents(root, good))
    if shared and related(bad["dir"], good["dir"]):
        return "verified", "both are %s runs and the replacement is defined in the project" \
            % "/".join(sorted(shared))
    # Compare what was named, not the shared runner prefix.
    close = difflib.SequenceMatcher(None, " ".join(operands(bad["cmd"])),
                                    " ".join(operands(good["cmd"]))).ratio() >= 0.7
    if close and bad["family"] == good["family"] and bad["dir"] == good["dir"]:
        return "candidate", "similar command passed afterwards; purpose not confirmed"
    return None


def mentioned(root, cwd, prompt):
    """Commands a prompt names, in the safe form, as (command, folder or None)."""
    found = []
    pattern = r"(?:make|just|npm run|pnpm|yarn|bun run|npm|tox -e|pytest|python3? -m \w+|" \
              r"python3?|bash|sh) [\w./:-]+|\./[\w./-]+"
    spans = re.findall(r"`([^`\n]{1,200})`", prompt) + re.findall(r"(?<![\w/])(?:%s)" % pattern,
                                                                  prompt)
    for span in spans[:12]:
        entry = parse(root, cwd, span.rstrip(".:,"))
        if entry:
            found.append((entry["cmd"], entry["dir"] if span.startswith("cd ") else None))
    return found


def where(folder):
    return folder + "/" if folder else "the project root"


def revalidate(root, rule, now):
    """Retire a recovery the checkout has outgrown, or bring it back. True when changed."""
    pair = rule["recovery"]
    retired = rule.get("retired") or {}
    if rule["status"] == "retired" and not (retired.get("by") == "recovery"
                                            and not retired.get("final")):
        return False
    if rule["status"] not in ("agreed", "retired"):
        return False
    reason = None
    if definition(root, pair["good"])[0] is False:
        reason = "`%s` is no longer defined in %s" % (pair["good"]["cmd"], where(pair["good"]["dir"]))
    elif pair["class"] in ("missing-target", "missing-script", "missing-file") \
            and definition(root, pair["bad"])[0] is True:
        reason = "`%s` exists again in %s" % (pair["bad"]["cmd"], where(pair["bad"]["dir"]))
    if reason and rule["status"] == "agreed":
        rule["status"] = "retired"
        rule["retired"] = {"by": "recovery", "at": now, "evidence": reason}
        return True
    if not reason and rule["status"] == "retired":
        rule["status"] = "agreed"
        del rule["retired"]
        return True
    return False
