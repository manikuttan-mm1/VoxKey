"""Spoken editing commands and text post-processing for voxkey.

A command fires only when a WHOLE phrase (one pause-delimited chunk) matches
it exactly, so "start a new line of business" dictates that sentence rather
than pressing Enter. Kept in its own module so the rules are unit testable
without a microphone, a keyboard, or the Whisper model.

Actions are interpreted by the daemon:
    ("key", [ydotool key specs])  press keys
    ("text", s)                   type s, attached to the previous word
    ("scratch", n)                delete the last n dictated phrases
"""

import re

# Key codes: 14 backspace, 15 tab, 28 enter, 29 ctrl, 42 shift, 1 esc,
# 30 a, 44 z, 47 v, 111 delete, 102 home, 107 end, 105/106 left/right.
GROUPS = [
    ("Formatting", {
        "new line": ("key", ["28:1", "28:0"]),
        "newline": ("key", ["28:1", "28:0"]),
        "next line": ("key", ["28:1", "28:0"]),
        "new paragraph": ("key", ["28:1", "28:0", "28:1", "28:0"]),
        "tab": ("key", ["15:1", "15:0"]),
    }),
    ("Editing", {
        "scratch that": ("scratch", 1),
        "delete that": ("scratch", 1),
        "delete word": ("key", ["29:1", "14:1", "14:0", "29:0"]),
        "delete all": ("key", ["29:1", "30:1", "30:0", "29:0",
                               "111:1", "111:0"]),
        "backspace": ("key", ["14:1", "14:0"]),
        "undo": ("key", ["29:1", "44:1", "44:0", "29:0"]),
        "redo": ("key", ["29:1", "42:1", "44:1", "44:0", "42:0", "29:0"]),
    }),
    ("Navigation", {
        "select all": ("key", ["29:1", "30:1", "30:0", "29:0"]),
        "home": ("key", ["102:1", "102:0"]),
        "end": ("key", ["107:1", "107:0"]),
        "escape": ("key", ["1:1", "1:0"]),
        # Paste is Ctrl+V. There is deliberately NO "copy": that would be
        # Ctrl+C, which interrupts the running process in a terminal - too
        # destructive for a command that can fire on a misheard phrase.
        "paste": ("key", ["29:1", "47:1", "47:0", "29:0"]),
    }),
    ("Submit", {
        "send it": ("key", ["28:1", "28:0"]),
        "submit": ("key", ["28:1", "28:0"]),
    }),
    ("Punctuation", {
        "period": ("text", "."),
        "full stop": ("text", "."),
        "comma": ("text", ","),
        "question mark": ("text", "?"),
        "exclamation mark": ("text", "!"),
        "colon": ("text", ":"),
        "semicolon": ("text", ";"),
        "open paren": ("text", "("),
        "close paren": ("text", ")"),
        "dash": ("text", "-"),
        "slash": ("text", "/"),
    }),
]

COMMANDS = {phrase: action for _group, table in GROUPS
            for phrase, action in table.items()}

_STRIP = re.compile(r"^[\s\W_]+|[\s\W_]+$")
_FILLERS = re.compile(
    r"\b(?:um+|uh+|erm+|hmm+|you know|i mean|sort of|kind of|like,)\b",
    re.IGNORECASE,
)
_REPEAT = re.compile(r"\b(\w+)(?:[ ,]+\1\b){2,}", re.IGNORECASE)


def normalize(phrase: str) -> str:
    """Lowercase, strip punctuation/whitespace: the command lookup key."""
    return _STRIP.sub("", phrase).lower()


def match_command(phrase: str):
    """Return (kind, payload) if the whole phrase is a command, else None."""
    return COMMANDS.get(normalize(phrase))


def tidy(text: str) -> str:
    """Cheap local cleanup applied to every phrase (no AI, no latency).

    Removes filler words and Whisper's degenerate repetition loops ("halle
    halle halle..."), then fixes the spacing that removal leaves behind.
    Deliberately conservative: it never rewords, so a wrong guess here can
    only ever cost a filler word.
    """
    out = _REPEAT.sub(r"\1", text)
    out = _FILLERS.sub("", out)
    out = re.sub(r"\s+([,.!?;:])", r"\1", out)
    out = re.sub(r"\s{2,}", " ", out).strip(" ,")
    return out


def listing() -> str:
    """Human-readable command reference for `voxkey --commands`."""
    lines = ["Say a command as a WHOLE phrase, on its own, with a pause",
             "either side. Anything else is dictated literally.", ""]
    for group, table in GROUPS:
        lines.append(group)
        lines.append("-" * len(group))
        # Group synonyms under one line. Actions carry lists, so key the
        # grouping on a hashable rendering of the action rather than itself.
        seen = {}
        for phrase, action in table.items():
            kind, payload = action
            key = (kind, tuple(payload) if isinstance(payload, list)
                   else payload)
            seen.setdefault(key, []).append(phrase)
        for _action, phrases in seen.items():
            lines.append("  " + " / ".join(f'"{p}"' for p in phrases))
        lines.append("")
    lines.append('Punctuation attaches to the previous word: "period" after')
    lines.append('"the pipeline runs" gives "the pipeline runs."')
    return "\n".join(lines)
