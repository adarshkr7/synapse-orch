"""OpenCode, version 2.

It loads plugins instead of running a program for every event. So there is one
plugin, ../opencode.js, which tells Synapse what happens in the words that
``read`` understands, and does what ``write`` answers.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from synapse.agents.signals import COMMAND, EDIT, OTHER, OWN, READ, Answer, Call, Signal, paths_in, set_by_you
from synapse.core.effort import LEVELS
from synapse.host.git import QUIET

NAME = "OpenCode"
MODELS = "provider/model, as listed by: opencode models"
EVENTS = ["Prompt", "Before", "After", "Permission", "End", "Failed", "Compacted", "Closed"]
_READS = {"read", "glob", "grep"}
_EDITS = {"edit", "write"}
_variants: dict[str, list[str]] = {}  # model -> its variants, asked for once
_MOVES = {"opencode_session_move", "opencode_worktree_create", "opencode_worktree_remove"}  # an agent stays where Synapse put it
_FILE = re.compile(r"^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+?)\s*$", re.M)
_LIMIT = re.compile(r"quota|rate.?limit|usage.?limit|budget|billing|credit|payment|unauthori[sz]ed|authenticat|api.?key", re.I)
_NO_MODEL = re.compile(r"\bmodel\b(?!\.\w).{0,80}(?:not found|not available|unavailable|unknown|does not exist)|(?:unknown|no such) model", re.I | re.S)


def program() -> list[str]:
    if own := set_by_you("opencode"):
        return own
    found = shutil.which("opencode")
    if not found:
        places = [Path.home() / ".opencode/bin/opencode.exe", Path.home() / ".opencode/bin/opencode"]
        return next(([str(p)] for p in places if p.exists()), [])
    real = Path(found).parent / "node_modules/@opencode/cli/bin/opencode.exe"
    return [str(real)] if os.name == "nt" and real.exists() else [found]  # the installed starter is a batch file, which mangles arguments


def _ask(*args: str) -> str:
    try:
        done = subprocess.run([*program(), *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=25, stdin=subprocess.DEVNULL, **QUIET)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout if done.returncode == 0 else ""


def too_old() -> str:
    """What is wrong with the installed version, or an empty string."""
    found = re.search(r"(\d+)\.\d+\.\d+", _ask("--version"))
    return f"version {found[0]} is too old. Synapse needs version 2: opencode upgrade --major" if found and int(found[1]) < 2 else ""


def full_name(model: str) -> str:
    """The model as OpenCode lists it. OpenCode itself accepts any name, and then fails at its first step."""
    names = [x.strip() for x in _ask("models").splitlines() if re.fullmatch(r"\s*[^\s/]+/\S+\s*", x)]
    if not model or not names:  # it could not be asked, so there is nothing to compare with
        return model
    plain, mark, variant = model.partition("#")
    short = plain.lower()
    for fits in (lambda n: n == short, lambda n: n.partition("/")[2] == short, lambda n: short in n):
        found = [n for n in names if fits(n.lower())]
        if len(found) == 1:
            return found[0] + mark + variant
        if found:
            raise ValueError(f"{model} could be {', '.join(found[:6])}. Write the whole name.")
    raise ValueError(f"OpenCode has no model called {model}. It lists: {', '.join(names[:12])}{' and more, see: opencode models' if len(names) > 12 else ''}")


def default_model() -> str:
    return ""  # each session knows its own, and says so when it joins


def levels(model: str) -> list[str]:
    """OpenCode calls them variants, and each model has its own. Empty if the model is not known."""
    if not model:
        return []
    if not _variants:
        try:
            listed = json.loads(_ask("--standalone", "api", "GET", "/api/model"))["data"]
            _variants.update({f"{m['providerID']}/{m['id']}": [v["id"] for v in m.get("variants") or []] for m in listed})
        except (ValueError, KeyError, TypeError):
            return []
    return [x for x in LEVELS if x in _variants.get(model.partition("#")[0], [])]


def set_effort(level: str) -> str:
    return ""  # Synapse does it itself, also in sessions that you opened


def whole(model: str, level: str) -> str:
    """Model and level the way OpenCode writes them."""
    return f"{model}#{level}" if model and level else model


def command(model: str, session: str, prompt: str, edits: bool, data: Path, level: str = "") -> list[str]:
    """Without the shared background service, so that the session ends with its window and has no login that is not meant for it."""
    return [*program(), "--standalone", *(["--session", session] if session else []), "--prompt", prompt]


def reopen(session: str) -> str:
    return f"opencode --session {session}"


def read(event: str, raw: dict[str, Any]) -> Signal | None:
    base = {"session": str(raw.get("session", "")), "folder": str(raw.get("folder", "")), "model": str(raw.get("model") or "")}
    if event == "Prompt":
        return Signal("prompt", **base, text=str(raw.get("text", "")))
    if event == "Before":
        return Signal("tool", **base, call=_call(raw))
    if event == "After":
        return Signal("ran", **base, call=_call(raw), text=str(raw.get("error") or ""))
    if event == "Permission":
        action, what = str(raw.get("action", "")), [str(x) for x in raw.get("resources") or []]
        if action == "question":
            return Signal("permission", **base, text="it has a question for you")
        return Signal("permission", **base, text=f"{action} {', '.join(what)}".strip(), call=Call(EDIT, what) if action == "edit" else None)
    if event == "End":
        return Signal("end", **base)
    if event == "Failed":
        said = f"{raw.get('type', '')} {raw.get('message', '')}".strip()
        if raw.get("status") in (401, 402, 403, 429) or _LIMIT.search(said) or _NO_MODEL.search(said):
            return Signal("limit", **base, text=" ".join(str(raw.get("message") or said).split())[:200])
        return None
    if event == "Compacted":
        return Signal("started", **base, source="compact")
    if event == "Closed":
        return Signal("closed", **base)
    return None


def _call(raw: dict[str, Any]) -> Call:
    name, args = str(raw.get("tool", "")), raw.get("input")
    args = args if isinstance(args, dict) else {"text": args}
    if name.startswith("synapse_"):
        return Call(OWN)
    if name in _READS:
        return Call(READ, [str(args.get("path") or ".")])
    if name in _EDITS:
        return Call(EDIT, [str(args.get("path", ""))])
    if name == "patch":
        return Call(EDIT, _FILE.findall("\n".join(x for x in args.values() if isinstance(x, str))))
    if name == "shell":
        return Call(COMMAND, command=str(args.get("command", "")), folder=str(args.get("workdir") or ""))
    if name in _MOVES:
        return Call(COMMAND, command="git worktree add")
    return Call(OTHER, list(paths_in(args)))


def write(event: str, answer: Answer) -> str:
    if not answer.kind:
        return ""
    words: dict[str, Any] = {"yes": True} if answer.kind == "yes" else {{"no": "no", "tell": "tell", "go on": "go"}[answer.kind]: answer.text}
    return json.dumps(words | ({"model": answer.model} if answer.model else {}))
