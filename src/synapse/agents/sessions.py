"""Opening an agent's CLI in a window of its own."""

from __future__ import annotations

import contextlib
import json
import os
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING

from synapse.agents.adapters import ADAPTERS
from synapse.core.settings import value
from synapse.core.state import Agent
from synapse.host import processes
from synapse.host.checks import clean_environment

if TYPE_CHECKING:
    from synapse.host.service import Service

# A CLI that is started from inside another session would otherwise believe that it belongs to it.
_INHERITED = re.compile(r"^(?:CLAUDECODE|CLAUDE_PID|CLAUDE_EFFORT|CLAUDE_CODE_(?:ENTRYPOINT|EXECPATH|SSE_PORT|CHILD_.*|SESSION_.*|MESSAGING_.*|STARTER_.*)|CODEX_SANDBOX.*|OPENCODE(?:_SESSION_ID|_TERMINAL)?|AGENT|AI_AGENT)$")
_LOGINS = ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN", "SSH_AUTH_SOCK")


def environment(data: Path) -> dict[str, str]:
    """Without your GitHub login: agents edit files, and only Synapse pushes them."""
    env = {k: v for k, v in clean_environment().items() if not _INHERITED.match(k) and k not in _LOGINS}
    empty = data / "no-login"
    empty.mkdir(exist_ok=True)
    count = int(env.get("GIT_CONFIG_COUNT", "0") or 0)
    env |= {
        "GH_CONFIG_DIR": str(empty), "GIT_TERMINAL_PROMPT": "0", "GIT_SSH_COMMAND": "false",
        "GIT_CONFIG_COUNT": str(count + 1), f"GIT_CONFIG_KEY_{count}": "credential.helper", f"GIT_CONFIG_VALUE_{count}": "",
    }  # fmt: skip
    return env


def types_join(a: Agent) -> bool:
    """Antigravity on Windows gets its first prompt typed, once it listens. See antigravity.listens."""
    return a.cli == "antigravity" and os.name == "nt"


def _logs(service: Service, a: Agent) -> list[Path]:
    return sorted((service.data / "windows").glob(f"{a.code}.*.log"))


def listens(service: Service, a: Agent) -> bool:
    try:
        return ADAPTERS[a.cli].listens(_logs(service, a)[-1].read_text(encoding="utf-8", errors="replace"))
    except (OSError, IndexError):
        return False


def first(service: Service, a: Agent) -> bool:
    """No agent of this CLI has joined from a window in this project yet, so the CLI may first ask whether you trust the folder."""
    return not any(x.cli == a.cli and x.opened_by_synapse and x.session for x in service.kernel.state.agents.values())


def open_window(service: Service, a: Agent) -> int:
    """Start the CLI so that it joins by itself. A closed agent continues its old conversation."""
    adapter = ADAPTERS[a.cli]
    if not adapter.program():
        raise OSError(f"{adapter.NAME} is not installed on this computer")
    edits = value(service.kernel.state.settings, "edits") == "allow"
    command = adapter.command(a.model, a.session, f"synapse join {a.code}", edits, service.data, a.level)
    extra = json.loads(os.environ.get(f"SYNAPSE_ARGS_{a.cli.upper()}", "[]"))  # for automated tests
    if types_join(a):
        for old in _logs(service, a):
            with contextlib.suppress(OSError):  # the one that ends only now still has it open
                old.unlink()
        log = service.data / "windows" / f"{a.code}.{time.time_ns()}.log"
        log.parent.mkdir(exist_ok=True)
        command = [*command[:-2], "--log-file", str(log)]
    command = [*command[:-1], *extra, command[-1]] if a.cli in ("claude", "codex") else [*command[:-2], *extra, *command[-2:]]
    if processes.running(a.pid, a.born):  # it starts again, for another effort
        if os.name == "nt":
            try:
                return processes.same_window(command, service.root, environment(service.data), a.pid)
            except OSError:
                pass  # then in a new one
        processes.end(a.pid)
    small = value(service.kernel.state.settings, "windows") == "minimised" and not first(service, a)
    return processes.open_terminal(command, service.root, environment(service.data), a.code, service.data / "windows" / a.code, small)
