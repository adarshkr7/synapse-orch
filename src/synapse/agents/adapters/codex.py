"""Codex. Its hooks look like Claude Code's, with other tools behind them."""

from __future__ import annotations

import json
import os
import re
import shutil
import tomllib
from pathlib import Path
from typing import Any

from synapse.agents.adapters import claude
from synapse.agents.signals import COMMAND, EDIT, OTHER, OWN, READ, Answer, Call, Signal, paths_in, set_by_you
from synapse.core.effort import LEVELS

NAME = "Codex"
MODELS = "any model name that codex -m accepts"
EVENTS = ["UserPromptSubmit", "PreToolUse", "PostToolUse", "PermissionRequest", "Stop", "SessionStart", "SessionEnd"]
_FILE = re.compile(r"^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+?)\s*$", re.M)
_FAILED = re.compile(r"(?:exit(?:ed with)? code:?|exit status)\s*(\d+)", re.I)


def home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def program() -> list[str]:
    if own := set_by_you("codex"):
        return own
    found = shutil.which("codex")
    if not found:
        return []
    script = Path(found).parent / "node_modules/@openai/codex/bin/codex.js"
    if script.exists() and (node := shutil.which("node")):  # the installed starter is a batch file, which mangles arguments
        return [node, str(script)]
    return [found]


def default_model() -> str:
    try:
        return str(tomllib.loads((home() / "config.toml").read_text(encoding="utf-8")).get("model", ""))
    except (OSError, ValueError):
        return ""


def levels(model: str) -> list[str]:
    """They differ for each model. Codex keeps a list, and takes an unknown level but then fails at the first turn."""
    try:
        listed = json.loads((home() / "models_cache.json").read_text(encoding="utf-8"))["models"]
        known = next(m for m in listed if m["slug"] == (model or default_model()))
        found = [x["effort"] for x in known["supported_reasoning_levels"]]
    except (OSError, ValueError, KeyError, TypeError, StopIteration):
        found = ["low", "medium", "high"]
    return [x for x in LEVELS if x in found]


def set_effort(level: str) -> str:
    return "/model"


def command(model: str, session: str, prompt: str, edits: bool, data: Path, level: str = "") -> list[str]:
    return [*program(), *(["resume", session] if session else []), *(["-m", model] if model else []), *(["-c", f"model_reasoning_effort={level}"] if level else []), prompt]


def reopen(session: str) -> str:
    return f"codex resume {session}"


def read(event: str, raw: dict[str, Any]) -> Signal | None:
    signal = claude.read(event, raw)
    if not signal:
        return None
    signal.model = str(raw.get("model") or "")
    if signal.call:
        signal.call = _call(raw)
        if event == "PostToolUse" and signal.call.kind == COMMAND:
            signal.text = _error(raw.get("tool_response"))
    if event == "PermissionRequest":
        signal.text = str((raw.get("tool_input") or {}).get("description") or signal.text)
    return signal


def _call(raw: dict[str, Any]) -> Call:
    name, args = str(raw.get("tool_name", "")), raw.get("tool_input") or {}
    if name.startswith("mcp__synapse__"):
        return Call(OWN)
    if name == "apply_patch":
        return Call(EDIT, _FILE.findall(str(args.get("command", ""))))
    if name == "Bash":
        return Call(COMMAND, command=str(args.get("command", "")), folder=str(args.get("workdir") or ""))
    return Call(READ if name == "view_image" else OTHER, list(paths_in(args)) if isinstance(args, dict) else [])


def _error(response: Any) -> str:
    """Codex reports commands that failed in the same way as others, with the exit code in the output."""
    if isinstance(response, dict):
        code = response.get("exit_code", (response.get("metadata") or {}).get("exit_code"))
        if code is not None:
            return "" if code == 0 else str(response.get("output") or response.get("stderr") or f"exit code {code}")
    text = response if isinstance(response, str) else json.dumps(response)
    found = _FAILED.search(text[:400])
    return text if found and found[1] != "0" else ""


write = claude.write
__all__ = ["Answer", "command", "default_model", "levels", "program", "read", "reopen", "set_effort", "write"]
