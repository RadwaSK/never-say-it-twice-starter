"""Values the session has called sensitive, so the writer can refuse them under another name.

A field such as "the loading door opens with <value>" carries no tell-tale word. The words
that mark the value are earlier in the conversation, so the PreToolUse hook reads the host's
transcript in memory. Nothing read here is returned to the model, stored, logged or hashed.
"""
import json
import re

MAX_TAIL = 2 * 1024 * 1024
LABEL = (r"(?:pass[ _-]?(?:word|wd|phrase|code)|pwd|secret|token|credential|cookie|otp|pin|"
         r"(?:api|access|private|signing|encryption|ssh|license)[ _-]?key|confidential|"
         r"(?:door|gate|alarm|safe|vault|lock|access|security|entry)[ _-]?(?:code|combination))")
# "<label...> is X", "<label>: X", "<LABEL_NAME>=X"; a few words may sit between.
AFTER = re.compile(r"%s[\w-]*(?:\s+(?!is\b|are\b)[\w-]+){0,4}?\s*(?:\bis\b|\bare\b|=|:|\bnow\b)"
                   r"\s*(?:now\s+|set to\s+)?[\"'`]?([^\s\"'`,;<>()]{3,64})" % LABEL, re.I)
BEFORE = re.compile(r"[\"'`]?([^\s\"'`,;<>()]{3,64})[\"'`]?\s+(?:is|as)\s+(?:the|our|a|my)\s+"
                    r"(?:[\w-]+\s+){0,2}?%s" % LABEL, re.I)
ASSIGNED = re.compile(r"\b[A-Z][A-Z0-9_]{2,}\s*=\s*[\"']?([^\s\"']{3,64})")
ORDINARY = frozenset("""the a an and not now set in on of to it its this that these those none null
true false yes empty unset required missing stored kept secret hidden here there value changed
same new old never always rotated confidential redacted removed""".split())


def texts(content):
    """What the person typed and what tools printed; not the assistant's or plugin's own words."""
    if isinstance(content, str):
        yield content
    elif isinstance(content, list):
        for block in content:
            if isinstance(block, dict):
                if block.get("type") == "text" and isinstance(block.get("text"), str):
                    yield block["text"]
                elif block.get("type") == "tool_result":
                    yield from texts(block.get("content"))


def values(path):
    found = set()
    try:
        with open(path, "rb") as handle:
            size = handle.seek(0, 2)
            handle.seek(max(0, size - MAX_TAIL))
            data = handle.read(MAX_TAIL).decode("utf-8", "replace")
    except (OSError, TypeError, ValueError):
        return found
    for line in data.splitlines():
        try:
            entry = json.loads(line)
            if entry.get("type") != "user":
                continue
            content = entry["message"]["content"]
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
        for text in texts(content):
            for pattern in (AFTER, BEFORE, ASSIGNED):
                for match in pattern.finditer(text[:200000]):
                    value = match.group(1).strip(".!?:").casefold()
                    if len(value) >= 3 and value not in ORDINARY:
                        found.add(value)
    return found


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for name, item in value.items():
            if name != "session_id":
                yield from strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)


def carries(tool_input, transcript_path):
    """True when a field of this write repeats a value the session labelled sensitive."""
    if not isinstance(transcript_path, str):
        return False
    secret = values(transcript_path)
    if not secret:
        return False
    fields = " ".join(strings(tool_input)).casefold()
    return any(re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(v), fields) for v in secret)
