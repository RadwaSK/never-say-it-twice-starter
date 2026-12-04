"""Which project paths is a tool call about to touch, and is it reading, editing or running?"""
import re
import shlex
from pathlib import Path

FILE_TOOLS = {"Read": "read", "Grep": "read", "Glob": "read", "Edit": "edit", "Write": "edit",
              "MultiEdit": "edit", "NotebookEdit": "edit"}
READERS = {"cat", "head", "tail", "less", "ls", "wc", "grep", "rg", "find", "diff", "stat"}
WRITERS = {"rm", "mv", "cp", "touch", "tee", "truncate", "patch", "ln", "rmdir", "mkdir", "chmod"}
MAX_TOKENS = 200


def relative(root, base, raw):
    """Project-relative real path of `raw`, or None if it belongs to another checkout."""
    try:
        path = Path(raw)
        full = (path if path.is_absolute() else base / path).resolve()
        if root not in full.parents:
            return None
        for folder in (full, *full.parents):
            if folder == root:
                break
            if (folder / ".git").exists():
                return None  # a nested repository or worktree keeps its own memory
        return full.relative_to(root).as_posix()
    except (OSError, ValueError, RuntimeError):
        return None


def shell(root, base, command):
    """Best effort over a command line: path arguments, following `cd`."""
    try:
        command = command.replace("\\\n", " ").replace("\n", " ; ")
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        tokens = list(lexer)[:MAX_TOKENS]
    except ValueError:
        return "run", []
    segments, redirected = [[]], False
    for index, token in enumerate(tokens):
        if token and set(token) <= set("();&|"):
            segments.append([])
        else:
            redirected |= token in (">", ">>", "&>") and tokens[index + 1:index + 2] != ["/dev/null"]
            segments[-1].append(token)
    actions, found = set(), []
    for words in filter(None, segments):
        while words and re.match(r"[A-Za-z_]\w*=", words[0]):
            words = words[1:]
        if not words:
            continue
        name, rest = Path(words[0]).name, words[1:]
        if name == "cd":
            if rest:
                base = base / rest[0]
            continue
        in_place = name in ("sed", "perl") and any(w.startswith("-i") for w in rest)
        git_write = name == "git" and rest[:1] and rest[0] in ("rm", "mv", "checkout", "restore")
        actions.add("edit" if name in WRITERS or in_place or git_write
                    else "read" if name in READERS else "run")
        here = relative(root, base, ".")
        if here and name not in READERS:
            found.append(here)  # working inside a scoped folder counts
        for word in words:
            word = word.split("=", 1)[1] if word.startswith("-") and "=" in word else word
            if not word or word.startswith(("-", ">", "<")):
                continue
            target = relative(root, base, word)
            if target and ((base / word).exists() or "/" in word):
                found.append(target)
    if redirected or "edit" in actions:
        action = "edit"
    else:
        action = "read" if actions == {"read"} else "run"
    return action, sorted(set(found))


def of(root, tool, tool_input, cwd):
    """(action, project-relative targets) for one PreToolUse event."""
    if not isinstance(tool_input, dict):
        return None, []
    base = Path(cwd) if isinstance(cwd, str) and cwd else root
    if tool == "Bash":
        command = tool_input.get("command")
        return shell(root, base, command[:8000]) if isinstance(command, str) else (None, [])
    if tool not in FILE_TOOLS:
        return None, []
    found = []
    for name in ("file_path", "notebook_path", "path"):
        raw = tool_input.get(name)
        if isinstance(raw, str) and raw:
            target = relative(root, base, raw)
            if target:
                found.append(target)
    return FILE_TOOLS[tool], found
