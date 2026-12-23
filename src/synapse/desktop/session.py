"""One open project: follows everything that happens in it, and runs your commands."""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from rich.text import Text

from synapse.core.kernel import Refused
from synapse.core.log import Event
from synapse.core.state import State
from synapse.desktop.picture import Picture, lines, pieces
from synapse.host import wire
from synapse.tui import views
from synapse.tui.commands import Console, Reply

RECENT = 200  # lines of activity that the page starts with
PAGE = 200  # lines of history at a time
TOGETHER = 0.08  # seconds during which events are collected before the page hears of them
_PAGES = {
    "Agents": "agents", "Tasks": "tasks", "What waits for what": "tasks", "Files": "files", "Report": "report", "Waiting for you": "needs",
    "Ready to merge": "needs", "Settings": "settings", "Help": "help", "Environment": "environment",
}  # fmt: skip

Line = tuple[float, str, frozenset[str], str]  # when, its pieces as JSON (small in memory), which agents and tasks it is about, what kind of news it is


class DesktopConsole(Console):
    """The same commands as in the terminal. Only the history is read from what the session already has."""

    async def _history(self, rest: str) -> Reply:
        what = rest
        if rest and not re.fullmatch(r"\d{4}-\d\d-\d\d", rest):
            a = self.ask(rest)
            what = a.id if a else self.task(rest).id if re.fullmatch(r"[TtJj]\d+", rest) else self.agent(rest).code
        return Reply("", f"History {what}".strip())


class Session:
    def __init__(self, root: Path, extra: tuple[str, ...], tell: Callable[[dict[str, Any]], None], first: Callable[[Session], Awaitable[None]] | None = None) -> None:
        self.root, self.extra, self.tell, self.first = root, extra, tell, first
        self.data = Path()
        self.state = State()
        self.console = DesktopConsole(self.state, [], self._send)
        self.picture = Picture()
        self.lines: list[Line] = []
        self.ready = False  # everything up to now has been read
        self.over = False
        self.trouble = ""
        self._pending: tuple[int, Callable[[], Awaitable[Reply]]] | None = None
        self._asked = 0
        self._panel: Callable[[], Text] | None = None
        self._touched: set[str] = set()
        self._moments: list[dict[str, str]] = []
        self._told = 0  # lines that the page has
        self._timer: asyncio.TimerHandle | None = None

    # ---- following ----------------------------------------------------------------

    def start(self) -> None:
        self.data = wire.ensure_running(self.root, *self.extra)

    async def follow(self) -> None:
        """Receive everything that happens, and reconnect if Synapse was restarted. Ends only after a shutdown."""
        await asyncio.to_thread(self.start)  # a problem at the first start is for the caller
        clock = asyncio.create_task(self._clock())
        try:
            while True:
                try:
                    async for message in wire.astream(self.data, "watch", after=self.state.seq):
                        if self.trouble:
                            self._trouble("")
                        self._take(message["events"])
                        if not self.ready:
                            self.tell({"screen": {"name": "opening", "project": self.root.name, "read": self.state.seq}})
                            if len(message["events"]) < 500:  # the past arrives in full batches
                                await self._caught_up()
                except wire.NotRunning:
                    pass
                if self.state.shut_down:
                    self.over = True
                    self._flush()
                    return
                self._trouble("Synapse stopped unexpectedly. Starting it again…")
                try:
                    await asyncio.to_thread(self.start)
                except wire.NotRunning as error:
                    self._trouble(str(error))
                    await asyncio.sleep(2)
                await asyncio.sleep(0.3)
        finally:
            clock.cancel()
            if self._timer:
                self._timer.cancel()

    async def _caught_up(self) -> None:
        self.ready = True
        self._moments.clear()
        self.tell(self.whole())
        if self.first:
            await self.first(self)

    def _take(self, events: list[dict[str, Any]]) -> None:
        for raw in events:
            event = Event.from_wire(raw)
            self.state.apply(event)
            d = event.data
            self._touched.update(x for x in (d.get("id"), d.get("task")) if isinstance(x, str))
            if text := views.describe(event, self.state):
                self._line(event.ts, text, event)
            if event.kind == "task.offered":
                self._moments.append({"kind": "offered", "agent": d["agent"], "task": d["id"]})
        if self.ready and events:
            self._soon()

    def _line(self, when: float, text: Text, event: Event) -> None:
        d, found = event.data, set()
        for x in (d.get("id"), d.get("task"), d.get("code"), d.get("agent"), d.get("from"), d.get("to")):
            if isinstance(x, str):
                found.add(x)
                if t := self.state.tasks.get(x):
                    found.update(filter(None, (t.agent, t.ask, t.about)))
        about = frozenset(x for x in found if views.mentions(event, self.state, x))
        self.lines.append((when, json.dumps(pieces(text, self.state), ensure_ascii=False, separators=(",", ":")), about, self._kind(event)))

    def _kind(self, event: Event) -> str:
        """News of the same kind can be shown together. An answer is never one of many."""
        d = event.data
        if event.kind == "task.done" and (t := self.state.tasks.get(d["id"])) and t.question:
            return "answer"
        return "agent.opening" if event.kind == "agent.joined" and not d["session"] else event.kind

    # ---- telling the page -------------------------------------------------------------

    def _soon(self) -> None:
        if not self._timer:
            self._timer = asyncio.get_running_loop().call_later(TOGETHER, self._flush)

    def _flush(self) -> None:
        if self._timer:
            self._timer.cancel()
            self._timer = None
        if not self.ready:
            return
        change = self.picture.change(self.state, self._touched, time.time())
        self._touched.clear()
        if len(self.lines) > self._told:
            change["lines"] = [[views.clock(at), json.loads(text), kind] for at, text, _, kind in self.lines[self._told :][-RECENT:]]
            self._told = len(self.lines)
        if self._moments:
            change["moments"], self._moments = self._moments[-8:], []
        if change:
            self.tell({"change": change})

    def whole(self) -> dict[str, Any]:
        """Everything the page needs when it starts."""
        self._told = len(self.lines)
        self._touched.clear()
        recent = [[views.clock(at), json.loads(text), kind] for at, text, _, kind in self.lines[-RECENT:]]
        about = {"project": self.root.name, "root": str(self.root), "demo": "--demo" in self.extra, "trouble": self.trouble}
        return {"all": {**about, **self.picture.whole(self.state, time.time()), "lines": recent}}

    def _trouble(self, text: str) -> None:
        if text != self.trouble:
            self.trouble = text
            if self.ready:
                self.tell({"change": {"trouble": text}})
            elif text:
                self.tell({"screen": {"name": "opening", "project": self.root.name, "read": self.state.seq, "trouble": text}})

    async def _clock(self) -> None:
        """Times such as "12 min" change without an event."""
        while True:
            await asyncio.sleep(5)
            self._flush()

    # ---- your commands ------------------------------------------------------------------

    async def _send(self, op: str, **args: Any) -> dict[str, Any]:
        try:
            return await wire.acall(self.data, op, **args)
        except wire.NotRunning:  # it crashed a moment ago: start it again and repeat once
            await asyncio.to_thread(self.start)
            return await wire.acall(self.data, op, **args)

    async def _answer(self, work: Awaitable[Reply]) -> dict[str, Any]:
        try:
            reply = await work
        except Exception as problem:  # the interface must survive anything
            reply = Reply(f"That did not work: {problem}")
        self._pending = None
        out: dict[str, Any] = {"action": reply.action}
        if reply.title:
            out["view"] = self._view(reply)
        elif reply.text:
            text = reply.text if isinstance(reply.text, Text) else Text(reply.text)
            if reply.confirm:
                self._asked += 1
                self._pending = (self._asked, reply.confirm)
                out["confirm"] = self._asked
                text = Text(text.plain.removesuffix("(y/n)").rstrip())
            out["said"] = lines(text, self.state)
        return out

    def _view(self, reply: Reply) -> dict[str, str]:
        """Which part of the page shows what the terminal shows in a panel."""
        title = reply.title
        if title in self.state.agents:
            return {"name": "agent", "of": title}
        if title in self.state.tasks:
            return {"name": "task", "of": title}
        if title in self.state.asks:
            return {"name": "ask", "of": title}
        if title.startswith("History"):
            return {"name": "history", "of": title[8:]}
        if title in _PAGES:
            return {"name": _PAGES[title]}
        text = reply.text if isinstance(reply.text, Text) else Text(reply.text)
        self._panel = reply.live or (lambda: text)
        return {"name": "panel", "of": title}

    async def run(self, line: str) -> dict[str, Any]:
        return await self._answer(self.console.run(line))

    async def confirm(self, number: int, yes: bool) -> dict[str, Any]:
        pending, self._pending = self._pending, None
        if not yes or not pending or pending[0] != number:
            return {"action": "", "said": lines(Text("Nothing was changed.", style=views.DIM), self.state)}
        return await self._answer(pending[1]())

    async def open_agents(self, cli: str, model: str, count: int, role: str, effort: str = "") -> dict[str, Any]:
        """The same as /add, with a role from the start."""

        async def send(op: str, **args: Any) -> dict[str, Any]:
            return await self._send(op, **args, **({"role": role.strip()} if op == "open" and role.strip() else {}))

        return await self._answer(Console(self.state, [], send).run(f"/add {cli} {model} {effort} {count}"))

    async def configure(self, name: str, value: str) -> dict[str, Any]:
        return await self._answer(self.console.run(f"/config {name} {value.strip() or 'none'}"))

    async def leave_closed(self, agents: str) -> dict[str, Any]:
        return await self._send("leave_closed", agents=agents.split())

    async def env(self, op: str, **args: str) -> dict[str, Any]:
        """Your .env files. A value only passes through: it is not kept here, and no message repeats it."""
        if op != "env" and not args["file"]:
            raise Refused("Which file?")
        try:
            return await self._send(op, **args)
        except (Refused, wire.NotRunning):
            raise
        except Exception as problem:
            raise Refused(f"That did not work ({type(problem).__name__}).") from None

    def suggest(self, line: str) -> list[list[str]]:
        return [[line, views.clean(note)] for line, note in self.console.suggestions(line)[:40]]

    # ---- reading ----------------------------------------------------------------------------

    def look(self, kind: str, of: str) -> list[list[list[str]]] | None:
        """The full text about one thing, in the words of the terminal interface."""
        s, now = self.state, time.time()
        if kind == "task" and of in s.tasks:
            return lines(views.task_view(s, s.tasks[of], now), s)
        if kind == "ask" and of in s.asks:
            return lines(views.ask_view(s, s.asks[of]), s)
        if kind == "agent" and of in s.agents:
            return lines(views.agent_view(s, s.agents[of], now), s)
        if kind == "report":
            return lines(views.report(s, now), s)
        if kind == "panel" and self._panel:
            return lines(self._panel(), s)
        return None

    def history(self, what: str, before: int) -> dict[str, Any]:
        """Newest first by page, oldest first within one. ``before``: 0, or where the last page began."""
        found: list[int] = []
        day = re.fullmatch(r"\d{4}-\d\d-\d\d", what)
        for i in range((before or len(self.lines) + 1) - 1, 0, -1):
            at, _, about, _ = self.lines[i - 1]
            if not what or (time.strftime("%Y-%m-%d", time.localtime(at)) == what if day else what in about):
                found.append(i)
                if len(found) > PAGE:
                    break
        more = len(found) > PAGE
        rows = [self.lines[i - 1] for i in reversed(found[:PAGE])]
        return {"rows": [[time.strftime("%Y-%m-%d", time.localtime(at)), views.clock(at), json.loads(text)] for at, text, _, _ in rows], "more": found[PAGE - 1] if more else 0}
