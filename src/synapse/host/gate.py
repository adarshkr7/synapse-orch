"""May this session do that? Asked before every tool call of a joined session.

The rules are in ARCHITECTURE.md, section 7. They keep careless agents apart;
they are not a wall against a program that wants to get out.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import tempfile
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from synapse.agents.signals import COMMAND, EDIT, OWN, READ, Call
from synapse.core.kernel import Refused
from synapse.core.settings import ENV_FILE, items
from synapse.core.state import Agent
from synapse.host import places

_CD = re.compile(r"""^\s*(?:cd|pushd|chdir|sl|Set-Location)\s+(?:/d\s+)?(?:-(?:Literal)?Path\s+)?("[^"]+"|'[^']+'|[^\s;&|]+)\s*(?:&&|;|\n|$)""", re.I)
_SPLIT = re.compile(r"&&|\|\||[;|\n&(){}`]|\$\(")
_READ_ONLY = {
    "status", "diff", "log", "show", "blame", "grep", "ls-files", "ls-tree", "rev-parse", "rev-list", "describe", "cat-file", "shortlog", "merge-base",
    "diff-tree", "for-each-ref", "name-rev", "check-ignore", "count-objects", "whatchanged", "version", "help",
}  # fmt: skip
_LISTS = {"branch": r"(?:\s+(?:-a|-r|-v+|--list|--all|--show-current))*\s*$", "tag": r"(?:\s+(?:-l|--list)\b.*)?$", "stash": r"\s+(?:list|show)\b", "remote": r"(?:\s+-v)?\s*$",
          "config": r"\s+(?:--get|--list|-l|get|list)\b", "reflog": r"(?:\s+show\b.*)?$"}  # fmt: skip
_GIT = re.compile(r"""^(?:\S*[\\/])?git(?:\.exe)?["']?((?:\s+(?:-[cC]\s+(?:"[^"]*"|'[^']*'|\S+)|--?[\w-]+(?:=\S+)?))*)\s+([a-z][\w-]*)(.*)$""", re.S)
_GH = re.compile(r"^(?:\S*[\\/])?gh(?:\.exe)?\s+([a-z-]+)(?:\s+([a-z-]+))?(.*)$", re.S)
_YOUR_ENV = re.compile(r"(?:\.\.[\\/]+){4,}(?:[\w.-]+[\\/]+)*\.env\b(?!\.(?:example|sample|template|dist)\b)", re.I)  # four folders up is your project
_PREFIX = re.compile(r"""^(?:(?:[A-Za-z_]\w*=\S*|sudo|env|time|exec|command|nohup|&)\s+)*["']?""")


def writes_with_git(command: str) -> str:
    """The first git or gh command in it that could change something, or an empty string."""
    for part in _SPLIT.split(command):
        part = _PREFIX.sub("", part.strip())
        if found := _GIT.match(part):
            sub, rest = found[2], found[3]
            if sub in _READ_ONLY or (sub in _LISTS and re.match(_LISTS[sub], rest)):
                continue
            return f"git {sub}"
        if found := _GH.match(part):
            group, action, rest = found[1], found[2] or "", found[3]
            if action in ("view", "list", "status", "diff", "checks") or group in ("status", "version", "help", "search"):
                continue
            if group == "api" and not re.search(r"(?:^|\s)(?:-X|--method|-f|-F|--field|--raw-field|--input)\b", f" {action} {rest}"):
                continue
            return f"gh {group}"
    return ""


def real(path: str) -> str:
    return places.fold(os.path.realpath(path))


def inside(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip("\\/") + os.sep)


def _below(path: str, folder: str) -> str:
    """The name inside ``folder``, for a path that is in it, however the two are spelled."""
    return "/".join(Path(os.path.realpath(path)).parts[len(Path(os.path.realpath(folder)).parts) :]) or "."


def _native(path: str) -> str:
    """Git Bash writes C:\\code as /c/code."""
    if os.name == "nt" and (found := re.match(r"^/([a-zA-Z])(/.*)?$", path)):
        return f"{found[1]}:{found[2] or '/'}"
    return os.path.expandvars(os.path.expanduser(path))


class Gate:
    def __init__(self, root: Path, handle: Callable[[str, dict[str, Any]], dict[str, Any]], merged: Callable[[str], Awaitable[None]]) -> None:
        self.handle, self._merged = handle, merged
        self.root = root
        self._root = real(str(root))
        self._local = real(str(root / ".synapse" / "local"))
        self._home = real(str(places.home()))
        self._temp = [real(tempfile.gettempdir()), *([] if os.name == "nt" else [real("/tmp")])]  # macOS has one for each user as well

    async def allow(self, a: Agent, call: Call, folder: str, settings: dict[str, str], active: bool) -> None:
        """Returns if the call is fine. Raises Refused with what to do instead."""
        if call.kind == OWN:
            return
        self.handle("step", {"session": a.session})  # stopped or finished sessions do nothing at all
        folder = _native(call.folder or folder or str(self.root))
        if a.with_you:
            self._yours(a, call, folder, active)
            if not (active and self._in_own(a, call, folder)):
                return
        if call.kind == COMMAND:
            await self._command(a, call.command, folder)
            return
        edits = []
        for path in call.paths:
            full = os.path.join(folder, _native(path))
            where, name = self._place(a, full, settings)
            if where == "forbidden":
                raise Refused("This folder belongs to Synapse and holds its keys. Leave it alone.")
            if where == "own" and call.kind == EDIT and ENV_FILE.search(name.lower()):
                raise Refused(f"Synapse writes {name}. If you need a variable that is not in it, use the variable tool.")
            if where == "own":
                edits.append(name)
            elif where == "elsewhere":
                raise Refused(self._point(a, name))
            elif call.kind == EDIT and where == "outside":
                raise Refused(f"{path} is not in your copy of the project. Edit files only in {a.workspace} .")
            elif call.kind != READ and where == "linked":
                raise Refused(f"{name} is shared by everyone and can only be read.")
            elif call.kind != READ and where == "records":
                raise Refused("Synapse writes .synapse/ itself. Use the remember tool to add something.")
        if edits and call.kind == READ:
            await self._ask("read", a, files=edits)
        elif edits:
            digests = await asyncio.to_thread(self._digests, a, edits)
            await self._ask("edit", a, files=edits, contents=digests)

    async def _ask(self, op: str, a: Agent, **args: Any) -> None:
        for _ in range(5):
            reply = self.handle(op, {"session": a.session, **args})
            if not reply.get("merging"):
                return
            await self._merged(a.code)  # its copy is being changed at this moment
        raise Refused("Your copy is being updated. Try again.")

    def _place(self, a: Agent, path: str, settings: dict[str, str]) -> tuple[str, str]:
        """Which kind of place a path is, and its name there."""
        seen, target, own = places.fold(os.path.normpath(path)), real(path), real(a.workspace) if a.workspace else ""
        if inside(target, self._home):
            return "forbidden", path
        if own and inside(target, own):
            name = _below(path, a.workspace)
            if name.lower() == ".git" or name.lower().startswith(".git/"):
                return "forbidden", name
            return ("records" if name.lower().startswith(".synapse/") else "own"), name
        for link in items(settings.get("link", "")):
            if inside(target, real(str(self.root / link))) and (own and inside(seen, places.fold(os.path.normpath(a.workspace))) or inside(seen, own or "?")):
                return "linked", link
        if inside(target, self._root):
            return "elsewhere", _below(path, str(self.root))
        return ("temporary" if any(inside(target, t) for t in self._temp) else "outside"), path

    def _point(self, a: Agent, name: str) -> str:
        """The path was in the main folder or in someone else's copy."""
        own = re.sub(r"^\.synapse/local/(?:worktrees/[^/]+|check)/?", "", name)
        if not a.workspace:
            return "You have no copy of the project yet. End your turn; tasks arrive by themselves."
        return f"That is not your copy of the project. Use {a.workspace}/{'' if own == '.' else own}".rstrip("/") + " ."

    async def _command(self, a: Agent, command: str, folder: str) -> None:
        if what := writes_with_git(command):
            raise Refused(f"{what} is not allowed. Synapse does all committing, branching, pushing and merging. Just edit the files and call finish.")
        own = real(a.workspace) if a.workspace else "?"
        started = _CD.match(command)
        where = real(os.path.join(folder, _native(started[1].strip("\"'")))) if started else real(folder)
        if not inside(where, own):
            raise Refused(f'Start the command with: cd "{a.workspace}"  followed by && or ; and the command. Commands may only run in your copy of the project.')
        if _YOUR_ENV.search(command):
            raise Refused(f"That is the user's own .env file. Yours is in {a.workspace} . If a variable is missing there, use the variable tool.")
        text = places.fold(command.replace("/", os.sep))
        text = re.sub(r"(?<![\w:])\\([a-z])\\", r"\1:\\", text) if os.name == "nt" else text
        mine = {places.fold(os.path.normpath(a.workspace)), own}
        for place in sorted(mine, key=len, reverse=True):
            text = text.replace(place, "")
        if any(p in text for p in {self._root, places.fold(os.path.normpath(str(self.root))), self._home}):
            raise Refused(f"This command uses a folder outside your copy of the project. Use the same paths below {a.workspace} .")
        await self._ask("command", a, command=command)

    def _yours(self, a: Agent, call: Call, folder: str, active: bool) -> None:
        """You are using this session yourself, so only the agents' copies are protected."""
        if call.kind == READ or (active and self._in_own(a, call, folder)):
            return
        if any(inside(real(os.path.join(folder, _native(p))), self._local) for p in call.paths) or re.search(r"\.synapse[\\/]+local", call.command):
            raise Refused("The folders in .synapse/local belong to the agents.")

    def _in_own(self, a: Agent, call: Call, folder: str) -> bool:
        if not a.workspace:
            return False
        if call.kind == COMMAND:
            started = _CD.match(call.command)
            return inside(real(os.path.join(folder, _native(started[1].strip("\"'")))) if started else real(folder), real(a.workspace))
        return bool(call.paths) and all(inside(real(os.path.join(folder, _native(p))), real(a.workspace)) for p in call.paths)

    def _digests(self, a: Agent, files: list[str]) -> dict[str, str]:
        """What is in the files right before the edit, to notice when someone goes back and forth."""
        found = {}
        for name in files:
            path = Path(a.workspace, name)
            try:
                if path.stat().st_size < 2_000_000:
                    found[name] = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
            except OSError:
                pass
        return found
