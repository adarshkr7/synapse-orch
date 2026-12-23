"""The agent's tools as a command, for sessions whose CLI does not show them to the model.

Usage: synapse-tool PROJECT_KEY NAME field=value ...

Antigravity leaves out all MCP tools during the first turn in a window, and
Synapse keeps an agent in one long turn. So its agents may use this instead.
Which agent is calling is found by the window that the command runs in.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

from synapse.agents.link import TOOLS, Link
from synapse.core.kernel import Refused
from synapse.host import places, processes, wire

_FIELDS = {t["name"]: list(t["inputSchema"]["properties"]) for t in TOOLS}
# One value: plain characters or a quoted text. Nothing in it can start a second command, in any shell.
_VALUE = r"""(?:[\w./:,=@+-]|'[^'&|<>^%!`$\r\n]*'|"[^"&|<>^%!`$\\\r\n]*")"""


def program() -> list[str]:
    own = Path(sys.executable).with_name("synapse-tool.exe" if os.name == "nt" else "synapse-tool")
    return [str(own)] if own.exists() else [sys.executable, "-I", "-m", "synapse.agents.tool"]


def _start(data: Path) -> str:
    first, *rest = program()
    call = "& " if os.name == "nt" else ""  # PowerShell needs this before a quoted path
    return " ".join([f"{call}'{first}'", *rest, data.name])


def explain(data: Path) -> str:
    start = _start(data)
    return (
        "Synapse's tools are called mcp_synapse_accept, mcp_synapse_finish and so on. If they are not in your tool list, run them as a command, "
        "exactly like this, with nothing before or after it:\n"
        f"{start} accept code=CODE files=a.py,b.py done_when='what counts as done'\n"
        f"{start} finish summary='what you did'\n"
        "In the same way: report text='...', ask question='...', variable name=NAME why='...', lock files=a.py, message to=AGENT text='...', remember kind=finding text='...'. "
        "Only for jobs that ask for them: plan text='...' done_when='...' after=1,2, reply text='...', finding about=T7 problem='...' evidence='...', "
        "verdict answer=pass text='...' grade=8, lesson text='...' replaces=none. "
        "Inside the quotation marks use only letters, digits, spaces and simple punctuation, on one line."
    )


def is_call(command: str, data: Path) -> bool:
    """Is this command one use of a tool and nothing else? Only then may it run without a question."""
    names = "|".join(_FIELDS)
    return bool(re.fullmatch(rf"{re.escape(_start(data))} +(?:{names})(?: +{_VALUE}+)*", command.strip()))  # a line break would start a second command


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    key, name, *rest = [*sys.argv[1:], "", ""][: max(2, len(sys.argv) - 1)]
    data = places.home() / "projects" / key
    if name not in _FIELDS or not (data / "address.json").exists():
        print(f"Usage: synapse-tool PROJECT {'|'.join(_FIELDS)} field=value ...")
        return 2
    given: dict[str, str] = {}
    field = ""
    for word in rest:  # a shell may have split a text in spite of its quotation marks
        start, found, value = word.partition("=")
        if found and start in _FIELDS[name]:
            field, given[start] = start, value
        elif field:
            given[field] += " " + word
    args = {k: [x.strip() for x in v.split(",") if x.strip()] if k == "files" else v for k, v in given.items()}
    link = Link(data)
    if name != "accept":
        try:
            who = wire.call(data, "whoami", pids=[pid for pid, _, _ in processes.ancestors(os.getpid())])
        except (Refused, wire.NotRunning) as problem:
            print(problem)
            return 1
        link.agent, link.attempt = who["agent"], who["attempt"]
    text, ok = link.use(name, args)
    print(text)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
