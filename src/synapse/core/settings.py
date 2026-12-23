"""Everything that /config can change."""

from __future__ import annotations

import re

SETTINGS: dict[str, tuple[str, str]] = {  # name -> (default, meaning)
    "test": ("", "The command that must pass before a pull request, such as pytest"),
    "workflow": ("full", "full: plan, work, verify, grade, learn. ask: the same, but you approve plans first. direct: only work and your tests"),
    "skip": ("", "Steps to leave out: plan, verify, judge, lessons"),
    "effort": ("", "How hard agents think at each step, such as: verify high, plan xhigh. Steps: plan, work, verify, judge, lessons"),
    "score": ("", "A command that measures the finished work of a prompt. The last number it prints is the score"),
    "setup": ("", "A command that prepares a workspace, such as npm ci"),
    "copy": ("", "Ignored files each workspace needs, such as a local database. For .env files, see /env"),
    "link": ("", "Large folders to share instead of copying, such as data/"),
    "resource": ("", 'Something only one agent may use at a time: benchmark "python bench*"'),
    "edits": ("ask", "May agents that Synapse opens edit files without asking in their window: ask or allow"),
    "windows": ("minimised", "How the terminals of agents open: minimised or front. The first one of each CLI in a project always opens in front"),
    "records": ("repo", "Where records are kept: repo or local"),
    "notify": ("on", "Desktop notification when something needs you: on or off"),
    "keep-awake": ("on", "Keep the laptop awake while agents work, except on battery: on or off"),
}
STEPS = ("plan", "verify", "judge", "lessons")  # the ones that can be left out
CHOICES = {"workflow": ("full", "ask", "direct"), "edits": ("ask", "allow"), "windows": ("minimised", "front"), "records": ("repo", "local"), "notify": ("on", "off"), "keep-awake": ("on", "off")}
COMMANDS = ("test", "setup", "score", "resource")  # these run on your computer, or decide about what runs
_RESOURCE = re.compile(r'\s*([A-Za-z][\w-]*)\s+(?:"([^"]+)"|(\S+))\s*(?:;|$)')


ENV_FILE = re.compile(r"(?:^|/)\.env(?!\.(?:example|sample|template|dist)$)(?:\.[\w-]+)*$")


def value(settings: dict[str, str], name: str) -> str:
    return settings.get(name, SETTINGS[name][0])


def problem(name: str, value: str) -> str | None:
    """Why this setting cannot be saved, or None."""
    if name not in SETTINGS:
        return f"There is no setting called {name}. Settings: {', '.join(SETTINGS)}."
    if name in CHOICES and value not in CHOICES[name]:
        return f"{name} can be {' or '.join(CHOICES[name])}."
    if name == "skip" and (odd := [x for x in items(value) if x not in STEPS]):
        return f"There is no step called {odd[0]}. Steps that can be left out: {', '.join(STEPS)}."
    if name == "resource" and value and not re.fullmatch(r"[A-Za-z][\w-]* off", value) and not resources(value):
        return 'A resource needs a name and a command pattern, for example: /config resource benchmark "python bench*"'
    if name in ("copy", "link") and any(p.startswith(("/", "\\", "..")) or ":" in p for p in items(value)):
        return f"{name} takes paths inside the project."
    if name == "copy" and (found := [p for p in items(value) if ENV_FILE.search(p)]):
        return f"{found[0]} is not copied, because it often holds passwords. Choose what agents get of it with /env."
    return None


def items(value: str) -> list[str]:
    """Paths in ``copy`` and ``link``, or steps in ``skip``, separated by commas or spaces."""
    return [p.replace("\\", "/").strip("/") for p in re.split(r"[,\s]+", value) if p.strip("/\\ ")]


def resources(value: str) -> dict[str, str]:
    """name -> command pattern."""
    return {m[1]: m[2] or m[3] for m in _RESOURCE.finditer(value)}


def with_resource(old: str, change: str) -> str:
    """``/config resource`` adds or replaces one name, and ``name off`` removes it."""
    found = resources(old)
    if change.endswith(" off"):
        found.pop(change.split()[0], None)
    else:
        found.update(resources(change))
    return "; ".join(f'{name} "{pattern}"' for name, pattern in found.items())
