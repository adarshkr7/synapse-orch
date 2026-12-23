"""Claude Code."""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path
from typing import Any

from synapse.agents.signals import COMMAND, EDIT, OTHER, OWN, READ, Answer, Call, Signal, paths_in, set_by_you

NAME = "Claude Code"
MODELS = "opus, sonnet, haiku, or any model name"
EVENTS = ["UserPromptSubmit", "PreToolUse", "PostToolUse", "PostToolUseFailure", "PermissionRequest", "Stop", "StopFailure", "SessionStart", "SessionEnd"]
_READS = {"Read": "file_path", "Glob": "path", "Grep": "path", "LS": "path", "NotebookRead": "notebook_path"}
_EDITS = {"Edit": "file_path", "Write": "file_path", "MultiEdit": "file_path", "NotebookEdit": "notebook_path"}
_LIMITS = {"rate_limit": "its usage limit is reached", "billing_error": "there is a billing problem", "authentication_failed": "it is not logged in"}


def program() -> list[str]:
    if own := set_by_you("claude"):
        return own
    found = shutil.which("claude") or next((str(p) for p in [Path.home() / ".local/bin/claude.exe", Path.home() / ".local/bin/claude"] if p.exists()), "")
    return [found] if found else []


def default_model() -> str:
    try:
        text = (Path.home() / ".claude" / "settings.json").read_text(encoding="utf-8")
        return os.environ.get("ANTHROPIC_MODEL") or json.loads(text).get("model") or ""
    except (OSError, ValueError, AttributeError):
        return os.environ.get("ANTHROPIC_MODEL", "")


def levels(model: str) -> list[str]:
    """Which levels of effort there are. It takes an unknown one with only a warning, so Synapse has to know them."""
    return ["low", "medium", "high", "xhigh", "max"]


def set_effort(level: str) -> str:
    """What to type in a session that you opened yourself."""
    return f"/effort {level or 'auto'}"


def command(model: str, session: str, prompt: str, edits: bool, data: Path, level: str = "") -> list[str]:
    return [*program(), *(["--model", model] if model else []), *(["--effort", level] if level else []), *(["--resume", session] if session else []), *(["--permission-mode", "acceptEdits"] if edits else []), prompt]


def reopen(session: str) -> str:
    return f"claude --resume {session}"


def read(event: str, raw: dict[str, Any]) -> Signal | None:
    base = {"session": raw.get("session_id", ""), "folder": raw.get("cwd", ""), "model": raw.get("model") or ""}
    if event == "UserPromptSubmit":
        return Signal("prompt", **{**base, "model": base["model"] or _model_of(raw.get("transcript_path", ""))}, text=str(raw.get("prompt", "")))
    if event == "PreToolUse":
        return Signal("tool", **base, call=_call(raw))
    if event in ("PostToolUse", "PostToolUseFailure"):
        return Signal("ran", **base, call=_call(raw), text=str(raw.get("error") or "failed") if event == "PostToolUseFailure" else "")
    if event == "PermissionRequest":
        call = _call(raw)
        return Signal("permission", **base, text=f"{raw.get('tool_name', '')} {call.command or ', '.join(call.paths)}".strip())
    if event == "Stop":
        effort = raw.get("effort")
        return Signal("end", **base, level=str(effort.get("level") or "") if isinstance(effort, dict) else "")
    if event == "StopFailure":
        why = _LIMITS.get(str(raw.get("error")))
        return Signal("limit" if why else "end", **base, text=why or "")
    if event == "SessionStart":
        return Signal("started", **base, source=str(raw.get("source", "")))
    if event == "SessionEnd":
        return None if raw.get("reason") in ("clear", "resume") else Signal("closed", **base)
    return None


def _call(raw: dict[str, Any]) -> Call:
    name, args = str(raw.get("tool_name", "")), raw.get("tool_input") or {}
    if name.startswith("mcp__synapse__"):
        return Call(OWN)
    if name in _READS:
        return Call(READ, [str(args.get(_READS[name]) or ".")])
    if name in _EDITS:
        return Call(EDIT, [str(args.get(_EDITS[name], ""))])
    if name in ("Bash", "PowerShell", "Monitor"):
        return Call(COMMAND, command=str(args.get("command", "")))
    if name == "EnterWorktree":
        return Call(COMMAND, command="git worktree add")
    return Call(OTHER, list(paths_in(args)))


def _model_of(transcript: str) -> str:
    """The last model that answered in this conversation, or the one you normally use."""
    try:
        with open(transcript, "rb") as file:
            file.seek(max(0, os.path.getsize(transcript) - 200_000))
            found = re.findall(rb'"model"\s*:\s*"(claude-[\w.\[\]-]+)"', file.read())
            if found:
                return found[-1].decode()
    except OSError:
        pass
    return default_model()


def write(event: str, answer: Answer) -> str:
    if answer.kind == "no":
        return json.dumps({"hookSpecificOutput": {"hookEventName": event, "permissionDecision": "deny", "permissionDecisionReason": answer.text}})
    if answer.kind == "go on":
        return json.dumps({"decision": "block", "reason": answer.text})
    if answer.kind == "tell":
        return json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": answer.text}})
    return ""
