"""Choosing a project, and the steps before Synapse can work in a new one. The same as in ``cli.py``, one step at a time."""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path
from typing import Any

from synapse.host import places, wire
from synapse.host.processes import QUIET

LARGE = 50 * 1024 * 1024  # GitHub warns about files from here on


# ---- recent projects ----------------------------------------------------------------------


def recent(limit: int = 12) -> list[dict[str, Any]]:
    """Projects you used on this computer, newest first. Every start of the background process leaves a note about itself."""
    found = []
    for note in (places.home() / "projects").glob("*/start.json"):
        try:
            command = json.loads(note.read_text(encoding="utf-8"))["command"]
            root, demo = Path(command[command.index("synapse.host.service") + 1]), "--demo" in command
            if root.is_dir():
                used = max(p.stat().st_mtime for p in note.parent.glob("events.db*"))
                found.append({"id": note.parent.name, "name": root.name, "root": str(root), "demo": demo, "at": used, "used": _ago(used), "running": _running(note.parent)})
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            continue  # a damaged note only means that this project is not listed
    return sorted(found, key=lambda p: -p["at"])[:limit]


def _running(data: Path) -> bool:
    try:
        return bool(wire.address(data))
    except wire.NotRunning:
        return False


def _ago(at: float) -> str:
    days = (time.mktime(time.strptime(time.strftime("%Y-%m-%d"), "%Y-%m-%d")) - at) / 86400
    if days < 0:
        return time.strftime("today at %H:%M", time.localtime(at))
    return "yesterday" if days < 1 else time.strftime("%Y-%m-%d", time.localtime(at))


# ---- the first start ------------------------------------------------------------------------


def git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace", **QUIET)


def next_step(root: Path) -> dict[str, Any] | None:
    """What is still missing before agents can work here, or None."""
    if not (root / ".git").exists():
        return {"step": "repository"}
    if not git(root, "rev-parse", "--verify", "-q", "HEAD").stdout.strip():
        files = _files(root)
        large = [f for f in files if (root / f).is_file() and (root / f).stat().st_size > LARGE]
        return {"step": "commit", "files": len(files), "large": large, "secrets": _secrets(root, [f for f in files if f not in large])}
    if not (places.data_folder(root) / "connected.json").exists():
        return {"step": "connect", "found": _installed()}
    return None


def _files(root: Path) -> list[str]:
    return sorted({f for f in git(root, "ls-files", "-z", "--others", "--cached", "--exclude-standard").stdout.split("\0") if f})


def _secrets(root: Path, files: list[str]) -> list[str]:
    from synapse.cli import _secrets_in

    return _secrets_in(root, files)


def _installed() -> list[str]:
    from synapse.agents.adapters import ADAPTERS
    from synapse.agents.connect import installed

    return [ADAPTERS[cli].NAME for cli in installed()]


def create_repository(root: Path) -> str:
    """Returns what went wrong, or nothing."""
    done = git(root, "init", "-q", "-b", "main", ".")
    return f"git could not create the repository: {(done.stderr or done.stdout).strip()}" if done.returncode else ""


def first_commit(root: Path, leave_out_large: bool, with_secrets: bool) -> str:
    """Looks again before it commits, because files may have changed while you were reading."""
    step = next_step(root)
    if not step or step["step"] != "commit":
        return ""
    if step["large"] and leave_out_large:
        with open(root / ".gitignore", "a", encoding="utf-8", newline="\n") as ignore:
            ignore.write("".join(f"/{f}\n" for f in step["large"]))
    if step["secrets"] and not with_secrets:
        return "Nothing was committed. Add those files to .gitignore, or choose to commit them anyway."
    done = git(root, "add", "-A")
    if not done.returncode:
        done = git(root, "commit", "-q", "--allow-empty", "-m", "First version")
    return f"git could not commit: {(done.stderr or done.stdout).strip()}" if done.returncode else ""


def connect(root: Path, yes: bool) -> list[str]:
    """Returns what you should know, one line each. A no is remembered too."""
    from synapse.agents.connect import Connector, installed

    connector = Connector(root, places.data_folder(root))
    if yes:
        return connector.connect(installed())
    connector.disconnect()
    return []
