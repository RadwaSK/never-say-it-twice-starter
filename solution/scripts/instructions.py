"""The target project's written instructions: find them, read them, edit single lines.

Only whole lines are replaced, removed or appended; every other byte stays as it was.
Work-log blocks, code fences, comment blocks, quotes and front matter are never touched.
A line this plugin wrote ends with <!-- pdna:KEY#ID -->.
"""
import contextlib
import hashlib
import os
import re
import tempfile
from pathlib import Path

MAX_FILE = 256 * 1024
MAX_FILES = 40
MAX_DEPTH = 5
SKIP_DIRS = {"node_modules", "vendor", "venv", "dist", "build", "target", "__pycache__"}
ROOT_FILES = ("CLAUDE.md", "CLAUDE.local.md", ".claude/CLAUDE.md")
MARKER = re.compile(r"\s*<!-- pdna:([a-z0-9._-]+)#(r\d+) -->")
BULLET = re.compile(r"^(\s*(?:[-*+]|\d+[.)])\s+)")
TMP_PREFIX = ".pdna-edit-"
PROTECTED = re.compile(r"(?ms)^[ \t]*<work-log>.*?</work-log>")


class EditError(Exception):
    """A refused edit. The message never quotes file content."""


def inside(root, path):
    real = path.resolve()
    return real == root or root in real.parents


def files(root):
    """Project-relative instruction files Claude Code loads from this checkout."""
    found = [n for n in ROOT_FILES if (root / n).is_file()]
    rules = root / ".claude" / "rules"
    if rules.is_dir():
        found += sorted(p.relative_to(root).as_posix() for p in rules.rglob("*.md") if p.is_file())
    seen = 0
    for folder, names, filenames in os.walk(root):
        here = Path(folder)
        depth = len(here.relative_to(root).parts)
        seen += 1
        names[:] = sorted(n for n in names if not n.startswith(".") and n not in SKIP_DIRS
                          and depth < MAX_DEPTH and not (here / n / ".git").exists())
        if depth:
            found += [(here / n).relative_to(root).as_posix()
                      for n in ("CLAUDE.md", "CLAUDE.local.md") if n in filenames]
        if seen > 2000:
            break
    return [n for n in found[:MAX_FILES] if inside(root, root / n)]


def base_of(name):
    """The folder an instruction file speaks about ("" for the whole project)."""
    parts = name.split("/")[:-1]
    return "" if parts[:1] == [".claude"] else "/".join(parts)


def read(root, name):
    """Bytes of an instruction file; b"" if absent, None if unusable."""
    path = root / name
    if not inside(root, path):
        return None
    if not path.exists():
        return b""
    try:
        if not path.is_file() or path.stat().st_size > MAX_FILE:
            return None
        data = path.read_bytes()
        data.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    return data


def split(data):
    return data.decode("utf-8").splitlines(keepends=True)


def editable(lines):
    """Indexes of ordinary prose lines: the only ones read as rules or ever changed."""
    open_lines, fence, block, front = [], None, None, False
    for index, raw in enumerate(lines):
        text = raw.strip()
        if index == 0 and text == "---":
            front = True
            continue
        if front:
            front = text != "---"
            continue
        if fence:
            if text.startswith(fence):
                fence = None
            continue
        if block:
            if block in text:
                block = None
            continue
        if text.startswith(("```", "~~~")):
            fence = text[:3]
            continue
        if "<work-log>" in text:
            if "</work-log>" not in text:
                block = "</work-log>"
            continue
        if text.startswith("<!--"):
            if "-->" not in text:
                block = "-->"
            continue
        if text and not text.startswith((">", "#")):
            open_lines.append(index)
    return open_lines


def alters_protected(root, tool, given, cwd):
    """Name of the instruction file whose <work-log> section this edit would change, or None."""
    if tool not in ("Edit", "Write", "MultiEdit") or not isinstance(given, dict) \
            or not isinstance(given.get("file_path"), str):
        return None
    try:
        path = (Path(cwd or root) / given["file_path"]).resolve()
        name = path.relative_to(root).as_posix()
    except (OSError, RuntimeError, ValueError):
        return None
    if path.name not in ("CLAUDE.md", "CLAUDE.local.md") and not name.startswith(".claude/rules/"):
        return None
    data = read(root, name)
    if not data:
        return None
    before = data.decode("utf-8").replace("\r\n", "\n")
    if tool == "Write":
        after = given.get("content")
    else:
        after = before
        edits = given.get("edits") if tool == "MultiEdit" else [given]
        for edit in edits if isinstance(edits, list) else []:
            old = edit.get("old_string") if isinstance(edit, dict) else None
            new = edit.get("new_string") if isinstance(edit, dict) else None
            if not (isinstance(old, str) and old and isinstance(new, str)):
                return None
            after = after.replace(old.replace("\r\n", "\n"), new.replace("\r\n", "\n"),
                                  -1 if edit.get("replace_all") else 1)
    if not isinstance(after, str):
        return None
    held = PROTECTED.findall(before)
    return name if held and PROTECTED.findall(after.replace("\r\n", "\n")) != held else None


def plain(line):
    """A line without bullet, marker or trailing reason, for equivalence checks."""
    text = MARKER.sub("", line.strip())
    text = BULLET.sub("", text)
    text = re.sub(r"\s*\((?:why|reason):[^()]*\)", "", text, flags=re.I)
    return " ".join(re.sub(r"[`*_\"']", "", text).split()).casefold().rstrip(" .!")


def home_file(root, rule):
    """The narrowest instruction file Claude loads for the rule's scope."""
    paths = (rule.get("moved") or {}).get("paths") or rule["scope"]["paths"]
    if len(paths) != 1:
        return "CLAUDE.md"
    folder = paths[0] if (root / paths[0]).is_dir() else os.path.dirname(paths[0])
    return folder + "/CLAUDE.md" if folder else "CLAUDE.md"


def render(root, name, rule):
    """The one written line for a rule, as it reads inside file `name`."""
    text = rule["claim"].replace("<!--", "").replace("-->", "").rstrip()
    paths = (rule.get("moved") or {}).get("paths") or rule["scope"]["paths"]
    base = base_of(name)
    if paths and paths != [base] and not all(p in text for p in paths):
        text += " (applies to: %s)" % ", ".join("`%s`" % p for p in paths)
    if rule["scope"].get("task"):
        text += " (when: %s)" % rule["scope"]["task"]
    if rule.get("rationale", "not stated") != "not stated":
        text += " (why: %s)" % re.sub(r"[()]", "", rule["rationale"]).rstrip(".")
    return "%s <!-- pdna:%s#%s -->" % (text, rule["key"], rule["id"])


def version(data):
    return hashlib.sha256(data).hexdigest()[:12]


def plan(root, name, replaces, new_line, key):
    """(old bytes, new bytes, diff lines) for one file.

    `replaces` are whole lines as written. `new_line` is None to remove only. Lines marked with
    `key` and lines equivalent to the new one count as the same statement: the first is
    replaced, the rest are removed.
    """
    data = read(root, name)
    if data is None:
        raise EditError("%s cannot be edited safely" % name)
    lines = split(data)
    allowed = editable(lines)
    wanted = {r.strip() for r in replaces}
    hits = [i for i in allowed if lines[i].strip() in wanted]
    missing = wanted - {lines[i].strip() for i in hits}
    if missing:
        raise EditError("%s no longer holds %d of the lines to replace (or they are in a "
                        "protected block); read the file again" % (name, len(missing)))
    if new_line is not None:
        target = plain(new_line)
        hits = sorted(set(hits) | {
            i for i in allowed
            if plain(lines[i]) == target
            or any(m.group(1) == key for m in MARKER.finditer(lines[i]))})
    ending = "\r\n" if b"\r\n" in data else "\n"
    result, diff = list(lines), []
    if hits and new_line is not None:
        first = hits[0]
        old = lines[first].rstrip("\r\n")
        if plain(old) == plain(new_line) and len(hits) == 1:
            return data, data, []  # already says this; leave the author's bytes alone
        bullet = BULLET.match(old)
        indent = bullet.group(1) if bullet else old[:len(old) - len(old.lstrip())]
        keep = next((i for i in hits if plain(lines[i]) == plain(new_line)), None)
        if keep is None:
            result[first] = indent + new_line + lines[first][len(old):]
            diff += ["-" + old, "+" + indent + new_line]
            keep = first
        drop = [i for i in hits if i != keep]
    else:
        drop = hits
    for index in drop:
        diff.append("-" + lines[index].rstrip("\r\n"))
        result[index] = ""
    if new_line is not None and not hits:
        if result and not result[-1].endswith(("\n", "\r")):
            result[-1] += ending
        added = "- " + new_line
        result.append(added + ending)
        diff.append("+" + added)
    return data, "".join(result).encode("utf-8"), diff


def write(root, name, old, new):
    """Replace the file only if it still holds `old`."""
    if old == new:
        return False
    path = (root / name).resolve()
    if not inside(root, path):
        raise EditError("instruction file leaves the project")
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp = tempfile.mkstemp(prefix=TMP_PREFIX, suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(new)
        os.chmod(temp, path.stat().st_mode & 0o777 if path.exists() else 0o644)
        if read(root, name) != old:
            raise EditError("%s changed while editing; nothing was written" % name)
        os.replace(temp, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temp)
    return True


def successor(rules, rule_id, key):
    """Follow supersession from a marked line's rule to the record that stands now."""
    by_id = {r["id"]: r for r in rules}
    rule = by_id.get(rule_id)
    for _ in range(len(rules)):
        if not rule or not rule.get("superseded_by"):
            break
        rule = by_id.get(rule["superseded_by"])
    return rule if rule and rule["key"] == key else None


def sync(root, rules):
    """Keep lines this plugin wrote current: rewrite superseded ones, remove inactive ones.

    Conditional rules are never kept in writing; they are checked live instead.
    """
    changed = []
    for name in files(root):
        data = read(root, name)
        if not data or b"<!-- pdna:" not in data:
            continue
        lines = split(data)
        result = list(lines)
        for index in editable(lines):
            marker = MARKER.search(lines[index])
            if not marker:
                continue
            rule = successor(rules, marker.group(2), marker.group(1))
            if rule is None or rule["status"] == "candidate":
                continue
            old = lines[index].rstrip("\r\n")
            end = lines[index][len(old):]
            if rule["status"] != "agreed" or "until" in rule:
                result[index] = ""
            elif rule["id"] != marker.group(2):
                bullet = BULLET.match(old)
                prefix = bullet.group(1) if bullet else ""
                line = render(root, name, rule)
                if plain(old) == plain(line):
                    continue
                result[index] = prefix + line + end
        new = "".join(result).encode("utf-8")
        with contextlib.suppress(OSError, EditError):
            if write(root, name, data, new):
                changed.append(name)
    return changed
