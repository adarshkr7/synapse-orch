"""The tools an agent gets: an MCP server that every connected session starts.

Usage: link.py DATA_FOLDER

It does not know which session it belongs to until ``accept`` brings a one-time
code. Everything is decided by Synapse; this only passes requests on.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

from synapse import __version__
from synapse.core.kernel import Refused
from synapse.host import wire

TEXT = {"type": "string"}
FILES = {"type": "array", "items": TEXT, "description": "Paths relative to your copy of the project"}


def tool(name: str, about: str, /, may: tuple[str, ...] = (), **fields: Any) -> dict[str, Any]:
    """``may``: fields that can be left out."""
    return {"name": name, "description": about, "inputSchema": {"type": "object", "properties": fields, "required": [f for f in fields if f not in may]}}


TOOLS = [
    tool("accept", "Confirm a Synapse task. Always the first call for a task, with the one-time code from its message.",
         code=TEXT, files={**FILES, "description": "The files you expect to change"}, done_when={**TEXT, "description": "What counts as done, in one or two sentences"}),
    tool("report", "Add a short progress note to the shared report. Also saves your work so far.", text=TEXT),
    tool("finish", "Say that the task is done, or give the answer to a question. Then end your turn; the checks start by themselves.",
         summary={**TEXT, "description": "What you did, in one to three sentences. For a question the whole answer: the user sees exactly this"}),
    tool("plan", "Only when a Synapse job asks you to plan: add one task to the plan. Call it once for each task, then finish.",
         text={**TEXT, "description": "What to do. Whoever does it sees only this and the user's prompt"},
         done_when={**TEXT, "description": "What counts as done, so that it can be tried out"},
         after={**TEXT, "description": "The numbers of earlier tasks of this plan that it needs, such as 1, 2. Or none"}),
    tool("reply", "Only when a Synapse job asks you to plan, and the user's prompt is only a question: the answer, which the user sees in full.", text=TEXT),
    tool("finding", "Only when a Synapse job asks you to verify or grade: report one problem that must be solved.",
         about={**TEXT, "description": "The task it belongs to, such as T7"}, problem={**TEXT, "description": "What is wrong, and what should happen instead"},
         evidence={**TEXT, "description": "What you ran and what came out, or the file and line"}),
    tool("verdict", "Only when a Synapse job asks you to verify or grade: your answer, after all findings. Then end your turn.", may=("grade",),
         answer={**TEXT, "enum": ["pass", "fail"]}, text={**TEXT, "description": "What you tried, and what came out, in one to three sentences. The user reads it"},
         grade={**TEXT, "description": "Only when grading: 0 to 10"}),
    tool("lesson", "Only when a Synapse job asks you to collect lessons: one lesson.",
         text={**TEXT, "description": "One sentence on one line, at most 200 characters"}, replaces={**TEXT, "description": "The number of an old lesson that this one replaces. Or none"}),
    tool("ask", "Ask the user something you cannot decide yourself. Then end your turn; the answer wakes you.", question=TEXT),
    tool("variable", "Ask the user for an environment variable that is missing or held back in .env. Then end your turn; you are woken when it is there.",
         name={**TEXT, "description": "Only its name, such as DATABASE_URL"}, why={**TEXT, "description": "What you need it for, in one sentence"}),
    tool("message", "Tell another agent something it needs to know. It cannot answer directly.", to={**TEXT, "description": "The agent's code"}, text=TEXT),
    tool("lock", "Ask for files that are locked by others, or for a shared thing. If they are not free, end your turn; you are woken when they are.", files=FILES),
    tool("remember", "Save something that other agents should know later.",
         kind={**TEXT, "enum": ["finding", "decision", "attempt"], "description": "attempt: an idea that was tried, and how it turned out"}, text=TEXT),
]  # fmt: skip


def arguments(name: str, given: dict[str, Any]) -> dict[str, Any]:
    """What an agent gave a tool, in the words of the kernel."""
    args = {k: v for k, v in given.items() if k in {f for t in TOOLS if t["name"] == name for f in t["inputSchema"]["properties"]}}
    return {"text": args.get("question", "")} if name == "ask" else args


class Link:
    def __init__(self, data: Path) -> None:
        self.data = data
        self.agent, self.attempt = "", 0

    def use(self, name: str, given: dict[str, Any]) -> tuple[str, bool]:
        """Call one tool. Returns the text for the agent and whether it worked."""
        args = arguments(name, given)
        if name != "accept":
            if not self.agent:
                return "Call accept first, with the one-time code from the task.", False
            args |= {"agent": self.agent, "attempt": self.attempt}
        for wait in (0, 1, 2, 4, 8):  # Synapse may be starting again after a crash
            time.sleep(wait)
            try:
                reply = wire.call(self.data, name, timeout=300, **args)
                self.agent, self.attempt = reply.get("agent") or self.agent, reply.get("attempt") or self.attempt
                return reply.get("text") or "Done.", True
            except Refused as error:
                return str(error), False
            except TypeError as error:
                return f"Something is missing: {error}", False
            except (OSError, wire.NotRunning):
                continue
        return "Synapse is not answering. End your turn and tell the user to run synapse.", False


def main() -> int:
    link = Link(Path(sys.argv[1]))
    for line in sys.stdin.buffer:
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if "id" not in message or "method" not in message:
            continue
        method, params = message["method"], message.get("params") or {}
        answer: dict[str, Any] = {"jsonrpc": "2.0", "id": message["id"]}
        if method == "initialize":
            about = {"name": "synapse", "version": __version__}
            answer["result"] = {"protocolVersion": params.get("protocolVersion", "2025-06-18"), "capabilities": {"tools": {}}, "serverInfo": about}
        elif method == "tools/list":
            answer["result"] = {"tools": TOOLS}
        elif method == "tools/call":
            text, ok = link.use(params.get("name", ""), params.get("arguments") or {})
            answer["result"] = {"content": [{"type": "text", "text": text}], "isError": not ok}
        elif method == "ping":
            answer["result"] = {}
        else:
            answer["error"] = {"code": -32601, "message": "not supported"}
        sys.stdout.buffer.write(json.dumps(answer).encode() + b"\n")
        sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
