"""Looks for keys and passwords before anything is committed."""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from dataclasses import asdict, dataclass

from synapse.core.settings import ENV_FILE

LARGEST = 95 * 1024 * 1024  # GitHub refuses files over 100 MB

_KINDS = {
    "a private key": r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY(?: BLOCK)?-----",
    "an AWS key": r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b",
    "a GitHub token": r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{60,})\b",
    "a GitLab token": r"\bglpat-[A-Za-z0-9_-]{20,}",
    "a Slack token": r"\bxox[abposr]-[A-Za-z0-9-]{20,}",
    "a Google key": r"\bAIza[0-9A-Za-z_-]{35}\b",
    "a Stripe key": r"\b[sr]k_live_[0-9A-Za-z]{20,}\b",
    "an Anthropic key": r"\bsk-ant-[A-Za-z0-9_-]{20,}",
    "an OpenAI key": r"\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{32,}",
    "an npm token": r"\bnpm_[A-Za-z0-9]{36}\b",
    "a password in a web address": r"\b[a-z][a-z0-9+.-]*://[^\s/:@'\"]+:[^\s/:@'\"{}$<>]{6,}@[\w.-]+",
}
_SHAPES = [(kind, re.compile(pattern)) for kind, pattern in _KINDS.items()]
_NAMED = re.compile(r"""(?i)(?:password|passwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key)["']?\s*(?:[:=]|=>)\s*["']([^"'\s]{16,})["']""")
_HUNK = re.compile(r"^@@ -\S+ \+(\d+)")


@dataclass(frozen=True)
class Found:
    path: str
    line: int
    what: str
    print: str  # a fingerprint, so that the secret itself is never written down

    def to_dict(self) -> dict:
        return asdict(self)


def fingerprint(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _random_looking(text: str) -> bool:
    if not (re.search(r"\d", text) and re.search(r"[A-Za-z]", text)):
        return False
    counts = Counter(text)
    return -sum(n / len(text) * math.log2(n / len(text)) for n in counts.values()) >= 3.5


def in_text(text: str) -> list[tuple[int, int, str]]:
    """(start, end, what it looks like) for everything suspicious in one text."""
    found = [(m.start(), m.end(), kind) for kind, shape in _SHAPES for m in shape.finditer(text)]
    found += [(m.start(1), m.end(1), "a password or key") for m in _NAMED.finditer(text) if _random_looking(m[1])]
    return sorted(found)


def in_diff(diff: str, known: dict[str, str] | None = None) -> list[Found]:
    """Only added lines count: what was there before is not this task's doing. ``known``: values from .env -> their names."""
    found: dict[str, Found] = {}
    path, line = "", 0
    for row in diff.splitlines():
        if row.startswith("+++ "):
            path = row[4:].removeprefix("b/").strip('"').rstrip("\t")
        elif hunk := _HUNK.match(row):
            line = int(hunk[1])
        elif row.startswith("+"):
            for value, name in (known or {}).items():
                if value in row:
                    found.setdefault(fingerprint(value), Found(path, line, f"the value of {name}", fingerprint(value)))
            for start, end, what in in_text(row[1:]):
                mark = fingerprint(row[1 + start : 1 + end])
                found.setdefault(mark, Found(path, line, what, mark))
            line += 1
    return list(found.values())


def in_name(path: str, size: int) -> Found | None:
    if ENV_FILE.search(path):
        return Found(path, 0, "a file with private settings", fingerprint(f"name:{path}"))
    if size > LARGEST:
        return Found(path, 0, f"a file of {size // (1024 * 1024)} MB, which GitHub refuses", fingerprint(f"size:{path}"))
    return None


def redact(text: str) -> str:
    """The same text with everything suspicious replaced."""
    end, parts = 0, []
    for start, stop, _ in in_text(text):
        if start >= end:
            parts += [text[end:start], "[removed]"]
            end = stop
    return "".join([*parts, text[end:]])
