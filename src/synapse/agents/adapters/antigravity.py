"""Google Antigravity (``agy``)."""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path
from typing import Any

from synapse.agents.signals import COMMAND, EDIT, OTHER, OWN, READ, Answer, Call, Signal, paths_in, set_by_you

NAME = "Antigravity"
MODELS = "any model name that agy --model accepts"
EVENTS = ["PreInvocation", "PreToolUse", "PostToolUse", "Stop"]
_READS = {"read_file", "view_file", "list_dir", "list_directory", "grep_search", "find_by_name", "codebase_search"}
_NAMED = re.compile(r"-(?:low|medium|high|xhigh)$")
_EDITS = {"write_file", "edit_file", "write_to_file", "replace_file_content", "multi_replace_file_content", "delete_file"}


def program() -> list[str]:
    if own := set_by_you("antigravity"):
        return own
    known = Path(os.environ.get("LOCALAPPDATA", "")) / "agy" / "bin" / "agy.exe"
    found = shutil.which("agy") or (str(known) if os.name == "nt" and known.exists() else "")
    return [found] if found else []


def default_model() -> str:
    try:
        text = (Path.home() / ".gemini" / "antigravity-cli" / "settings.json").read_text(encoding="utf-8")
        return str(json.loads(text).get("model", ""))
    except (OSError, ValueError, AttributeError):
        return ""


def levels(model: str) -> list[str]:
    """Its own models have the level at the end of their name, such as gemini-helium-high, and take no other one."""
    return ["low", "medium", "high", "xhigh"] if _NAMED.search(model) else ["none", "low", "medium", "high", "xhigh", "max"]


def set_effort(level: str) -> str:
    return "/model"


def command(model: str, session: str, prompt: str, edits: bool, data: Path, level: str = "") -> list[str]:
    settings = data / "antigravity.json"  # its question about Synapse's own tools is answered here, and nothing else
    settings.write_text(json.dumps({"permissions": {"allow": ["mcp(synapse/*)"]}}), encoding="utf-8")
    if level and _NAMED.search(model):
        model, level = _NAMED.sub(f"-{level}", model), ""
    # Without its shared background server, so that closing the window really ends the session.
    return [
        *program(), "--no-server", "--settings", str(settings), *(["--model", model] if model else []), *(["--effort", level] if level else []), *(["--mode", "accept-edits"] if edits else []),
        *(["--conversation", session] if session else []), "--prompt-interactive", prompt,
    ]  # fmt: skip


def listens(log: str) -> bool:
    """Has it loaded the project's hooks? That comes after its login and its question whether you trust the folder.

    A prompt given on the command line is sometimes sent a moment earlier. Then the whole turn passes without Synapse.
    """
    return bool(re.search(r"Experiments refreshed after login.*?loaded [1-9]\d* named hooks", log, re.S))


def reopen(session: str) -> str:
    return f"agy --conversation {session}"


def read(event: str, raw: dict[str, Any]) -> Signal | None:
    folder = raw.get("cwd") or next(iter(raw.get("workspacePaths") or []), "")
    model = str(raw.get("modelName") or "")
    base = {"session": str(raw.get("conversationId", "")), "folder": str(folder), "model": "" if model == "auto" else model}
    if event == "PreInvocation":  # before every model call; only the first one of a turn can follow something you typed
        said = raw.get("lastUserInput") or ""
        return Signal("step" if raw.get("invocationNum") else "prompt", **base, text=said if isinstance(said, str) else json.dumps(said))
    if event == "PreToolUse":
        return Signal("tool", **base, call=_call(raw))
    if event == "PostToolUse":
        return Signal("ran", **base, call=_call(raw), text=str(raw.get("error") or ""))
    if event == "Stop":
        return None if raw.get("terminationReason") == "USER_CANCELED" else Signal("end", **base)
    return None


def _call(raw: dict[str, Any]) -> Call:
    used = raw.get("toolCall") or {}
    name, args = str(used.get("name", "")), used.get("args") or {}
    if name == "call_mcp_tool" or name.startswith(("mcp_", "synapse")):
        server = str(args.get("ServerName") or args.get("serverName") or args.get("server") or name)
        return Call(OWN if "synapse" in server.lower() else OTHER, [] if "synapse" in server.lower() else list(paths_in(args)))
    if name in ("run_command", "PowerShell"):
        return Call(COMMAND, command=str(args.get("CommandLine") or args.get("command") or ""), folder=str(args.get("Cwd") or ""))
    paths = [str(args[k]) for k in ("Path", "AbsolutePath", "TargetFile", "DirectoryPath", "SearchPath", "SearchDirectory") if args.get(k)] or list(paths_in(args))
    if name in _READS:
        return Call(READ, paths or ["."])
    return Call(EDIT if name in _EDITS else OTHER, paths)


def write(event: str, answer: Answer) -> str:
    if answer.kind == "no":
        return json.dumps({"decision": "deny", "reason": answer.text})
    if answer.kind == "go on":
        return json.dumps({"decision": "continue", "reason": answer.text})
    if event == "PreInvocation":
        steps = [{"systemMessage": {"systemMessage": answer.text}}] if answer.kind == "tell" else []
        return json.dumps({"injectSteps": steps, "terminationBehavior": ""})
    if event == "Stop":
        return json.dumps({"decision": "allow"})
    if event == "PreToolUse":
        if answer.kind == "yes":  # one of Synapse's own tools, run as a command
            return json.dumps({"decision": "auto_approve"})
        return ""  # its own permission questions stay as they are
    return "{}"
