"""Lessons from earlier work, in one marked section of AGENTS.md and CLAUDE.md.

They steer every agent, so they only ever arrive as a change that you merge.
Nothing outside the marks is touched. ARCHITECTURE.md, section 9.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from synapse.host.git import QUIET, Git, GitError

START, END = "<!-- synapse:lessons:start -->", "<!-- synapse:lessons:end -->"
HEADING = "## Lessons from earlier work"
_SECTION = re.compile(re.escape(START) + r"(.*?)" + re.escape(END), re.S)
_IMPORTS = re.compile(r"(?:^|\s)@(?:\.{1,2}/)*AGENTS\.md\b", re.I)


class Damaged(Exception):
    """Someone removed one of the two marks. Guessing where the section ends could destroy your own words."""


def read(text: str) -> list[str]:
    """The lessons in the section, as they are now. You may have changed them."""
    found = _SECTION.search(text)
    lines = found[1].splitlines() if found else []
    return [line.strip()[2:].strip() for line in lines if line.strip().startswith(("- ", "* "))]


def write(text: str, add: list[str], drop: set[str]) -> str:
    """The same text with other lessons in its section. Everything else stays, down to the last byte."""
    line = "\r\n" if "\r\n" in text else "\n"
    marks = text.count(START), text.count(END)
    found = _SECTION.search(text)
    if marks not in ((0, 0), (1, 1)) or marks == (1, 1) and not found:
        raise Damaged
    if not found:
        gap = "" if not text else line if text.endswith(("\n", "\r")) else line * 2
        section = line.join([START, HEADING, "", *(f"- {x}" for x in dict.fromkeys(add)), END])
        return f"{text}{gap}{section}{line}"
    kept = []
    for row in found[1].splitlines():
        words = row.strip()[2:].strip() if row.strip().startswith(("- ", "* ")) else None
        if words is None or words not in drop:
            kept.append(row)
    while kept and not kept[-1].strip():
        kept.pop()
    there = set(read(text))
    kept += [f"- {x}" for x in dict.fromkeys(add) if x not in there]
    if kept and kept[0].strip():
        kept.insert(0, "")
    return text[: found.start(1)] + line.join([*kept, ""]) + text[found.end(1) :]


@dataclass
class File:
    name: str
    mode: str
    text: str


def _bytes(git: Git, *args: str, data: bytes | None = None) -> bytes:
    """Git without any translation of line ends or characters."""
    done = subprocess.run(["git", *args], cwd=git.root, capture_output=True, input=data, timeout=120, **QUIET)
    if done.returncode:
        raise GitError(f"git {args[0]}: {done.stderr.decode('utf-8', 'replace').strip()[-300:]}")
    return done.stdout


def _find(git: Git, commit: str) -> dict[str, File]:
    """AGENTS.md and CLAUDE.md in this commit, whatever way they are spelled."""
    found: dict[str, File] = {}
    for row in [*git.names("ls-tree", "-z", commit), *git.names("ls-tree", "-z", commit, ".claude/")]:
        about, _, name = row.partition("\t")
        mode, kind, blob = about.split()
        key = name.lower()
        if kind == "blob" and key in ("agents.md", "claude.md", ".claude/claude.md"):
            # Characters that are not UTF-8 survive the way there and back.
            found[key] = File(name, mode, _bytes(git, "cat-file", "blob", blob).decode("utf-8", "surrogateescape"))
    return found


def _links(f: File | None) -> bool:
    return bool(f) and f.mode == "120000"


def places(there: dict[str, File], clis: set[str]) -> list[File]:
    """Which files get the lessons, so that everyone reads them and nobody's own rules get hidden."""
    agents, claude = there.get("agents.md"), there.get("claude.md") or there.get(".claude/claude.md")
    found = []
    if agents and not _links(agents):
        found.append(agents)
    elif not agents and (not claude or clis & {"codex", "antigravity"} and "opencode" not in clis):
        found.append(File("AGENTS.md", "100644", ""))
    if claude and not _links(claude) and not (found and _IMPORTS.search(claude.text)):
        found.append(claude)
    return found


def known(git: Git, commit: str) -> list[str]:
    """All lessons in this version of the project."""
    return list(dict.fromkeys(x for f in _find(git, commit).values() if not _links(f) for x in read(f.text)))


@dataclass
class Written:
    head: str
    changed: list[str] = field(default_factory=list)
    words: list[dict[str, str]] = field(default_factory=list)  # the lessons that ``main`` does not have
    problem: str = ""


def commit(git: Git, index: Path, on: str, main: str, learned: list[dict[str, str]], clis: set[str], message: str) -> Written:
    """One commit on ``on`` with the new lessons, made without touching any folder."""
    env = {"GIT_INDEX_FILE": str(index)}
    git("read-tree", on, env=env)
    damaged, drop, changed = [], {x["replaces"] for x in learned if x["replaces"]}, []
    for f in places(_find(git, on), clis):
        try:
            text = write(f.text, [x["text"] for x in learned if x["text"] not in drop], drop)
        except Damaged:
            damaged.append(f.name)
            continue
        if text != f.text:
            blob = _bytes(git, "hash-object", "-w", "--stdin", data=text.encode("utf-8", "surrogateescape")).decode().strip()
            git("update-index", "--add", "--cacheinfo", f"{f.mode},{blob},{f.name}", env=env)
            changed.append(f.name)
    tree = git("write-tree", env=env)
    head = on if tree == git.tree(on) else git("commit-tree", tree, "-p", on, "-m", message)
    before = known(git, main)
    after = known(git, head)
    words = [x for x in learned if x["text"] in after and x["text"] not in before]
    problem = f"One of the two marks around the lessons is missing in {' and '.join(damaged)}. Put it back, or delete the other one too." if damaged and not changed else ""
    return Written(head, git.names("diff", "--name-only", "--no-renames", "-z", main, head), words, problem)
