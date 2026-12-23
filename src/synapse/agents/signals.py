"""What a CLI tells Synapse and what Synapse answers, in one form for all of them.

Each file in ``adapters/`` translates one CLI's hook format to and from this.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

OWN = "own"  # one of the tools Synapse gave it
READ, EDIT, COMMAND, OTHER = "read", "edit", "command", "other"


@dataclass
class Call:
    """One use of a tool."""

    kind: str
    paths: list[str] = field(default_factory=list)
    command: str = ""
    folder: str = ""  # where it runs, if the call says so itself


@dataclass
class Signal:
    kind: str  # prompt, tool, ran, step, end, started, closed, limit or permission
    session: str
    folder: str = ""
    model: str = ""
    level: str = ""  # the effort it uses, if the CLI says so
    text: str = ""  # what was typed, what went wrong, or what it asks for
    call: Call | None = None
    source: str = ""  # for "started": startup, resume, clear or compact


@dataclass
class Answer:
    kind: str = ""  # "" (nothing to say), "no", "yes", "tell" or "go on"
    text: str = ""
    model: str = ""  # the model and effort for this agent, for a CLI that can be told while it runs


def set_by_you(cli: str) -> list[str]:
    """A program to use instead of the installed one, as a JSON list in SYNAPSE_PROGRAM_CLAUDE and so on."""
    return [str(x) for x in json.loads(os.environ.get(f"SYNAPSE_PROGRAM_{cli.upper()}") or "[]")]


def paths_in(args: dict[str, Any]) -> Iterator[str]:
    """Arguments of an unknown tool that name a file or folder."""
    for name, value in args.items():
        key = name.lower().replace("_", "")
        if key.endswith(("path", "file", "filename", "directory", "dir", "paths", "files")) or key == "folder":
            for one in value if isinstance(value, list) else [value]:
                if isinstance(one, str) and one and "\n" not in one and "://" not in one:
                    yield one
