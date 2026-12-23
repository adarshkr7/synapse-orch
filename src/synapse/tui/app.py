"""The terminal interface: a window on the background process. It holds no logic, so closing it stops nothing."""

from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import Awaitable, Callable
from importlib.resources import files
from pathlib import Path
from typing import Any

from rich.table import Table
from rich.text import Text
from textual import events, work
from textual.app import App, ComposeResult
from textual.containers import Horizontal, ItemGrid, Vertical, VerticalScroll
from textual.message import Message
from textual.widgets import RichLog, Static, TextArea

from synapse.core import workflow
from synapse.core.log import Event
from synapse.core.state import CHECKING, HELD, QUEUED, WAITING, WORKING, Agent, State
from synapse.host import wire
from synapse.tui import views
from synapse.tui.commands import Console, Reply

SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
MARKS = {"idle": "○", "waiting": "◐", "with you": "◆", "stopped": "■", "closed": "·"}


class Card(Static):
    """One agent."""

    DEFAULT_CSS = """
    Card { height: 6; border: round $surface-lighten-2; padding: 0 1; }
    """

    def show(self, state: State, a: Agent, frame: int, now: float) -> None:
        status, task = state.status_of(a), state.tasks.get(a.task or "")
        shade = views.colour(a)
        self.styles.border = ("round", shade if status == WORKING else "#3b4252")
        self.border_title = Text(a.code, style=f"bold {shade}")
        self.border_subtitle = Text(views.one_line(a.computer, 18) or "this computer", style=views.DIM)
        out, room = Text(), max(20, self.content_size.width or 32)
        mark = SPINNER[frame % len(SPINNER)] if status == WORKING else MARKS.get(status, "○")
        out.append(f"{mark} {status}", views.STATE_COLOURS[status])
        extra = [views.span(now - task.started_at) if task and task.started_at else "", "paused" if a.paused else "", "simulated" if a.simulated else ""]
        out.append("  " + "  ".join(x for x in extra if x) + "\n", views.DIM)
        if task:
            out.append(f"{task.id} ", "bold")
            out.append(views.one_line(task.text, room - len(task.id) - 1) + "\n")
        else:
            out.append((f"finished {a.done} {'task' if a.done == 1 else 'tasks'}" if a.done else "ready for work") + "\n", views.DIM)
        out.append(views.one_line(views.doing(state, a), room) + "\n", views.DIM)
        held = [lock.path for lock in state.locks.values() if lock.agent == a.code]
        out.append(views.one_line(", ".join(held), room), "italic " + views.DIM)
        self.update(out)


class Prompt(TextArea):
    """Enter sends. Up and Down bring back earlier prompts."""

    class Sent(Message):
        def __init__(self, text: str) -> None:
            super().__init__()
            self.text = text

    class Complete(Message):
        pass

    def __init__(self) -> None:
        super().__init__(id="prompt", placeholder="Type what you want done, @agent to choose who, / for commands", highlight_cursor_line=False, compact=True)
        self.earlier: list[str] = []
        self.at = 0

    async def _on_key(self, event: events.Key) -> None:
        if event.key == "enter":
            event.prevent_default().stop()
            text = self.text.strip()
            if text:
                if not self.earlier or self.earlier[-1] != text:
                    self.earlier.append(text)
                self.at = len(self.earlier)
                self.text = ""
                self.post_message(self.Sent(text))
        elif event.key in ("ctrl+j", "shift+enter"):
            event.prevent_default().stop()
            self.insert("\n")
        elif event.key == "tab":
            event.prevent_default().stop()
            self.post_message(self.Complete())
        elif (event.key == "up" and self.cursor_location[0] == 0) or (event.key == "down" and self.cursor_location[0] == self.document.line_count - 1):
            event.prevent_default().stop()
            self.at = max(0, min(len(self.earlier), self.at + (-1 if event.key == "up" else 1)))
            self.set_text(self.earlier[self.at] if self.at < len(self.earlier) else "")
        else:
            await super()._on_key(event)

    def set_text(self, text: str) -> None:
        self.text = text
        self.move_cursor(self.document.end)


class SynapseApp(App[str]):
    TITLE = "Synapse"
    ENABLE_COMMAND_PALETTE = False
    CSS = """
    Screen { background: #0d1117; color: #e6edf3; }
    #top { height: 4; padding: 0 2; }
    #mark { width: 7; text-style: bold; }
    #logo { width: 26; color: #d2a8ff; text-style: bold; }
    #facts { width: 1fr; height: 3; }
    #agents { height: auto; max-height: 45%; padding: 0 1; }
    #cards { grid-gutter: 0 1; height: auto; }
    #empty { padding: 0 2; height: auto; color: #8b93a7; }
    #asks { height: auto; max-height: 5; padding: 0 3 1 3; }
    #activity { height: 1fr; padding: 0 2; background: #0d1117; scrollbar-size-vertical: 1; scrollbar-color: #3b4252; scrollbar-background: #0d1117; }
    #panel { height: 1fr; display: none; border: round #3b4252; padding: 0 2; margin: 0 1; scrollbar-size-vertical: 1;
        scrollbar-color: #3b4252; scrollbar-background: #0d1117; border-title-color: #e6edf3; border-title-style: bold; border-subtitle-color: #8b93a7; }
    #bottom { height: auto; }
    #hints { height: auto; max-height: 7; padding: 0 3; color: #8b93a7; }
    #prompt { height: auto; max-height: 8; border: round #6ea8fe; margin: 0 1; padding: 0 1; background: #0d1117; }
    #status { height: 1; padding: 0 3; color: #8b93a7; }
    """
    BINDINGS = [
        ("escape", "close_panel", "Close"),
        ("ctrl+c", "interrupt", "Clear or close"),
        ("pageup", "page(-1)", "Up"),
        ("pagedown", "page(1)", "Down"),
    ]

    def __init__(self, root: Path, data: Path, start: Callable[[], object]) -> None:
        super().__init__()
        self.root, self.data, self.start = root, data, start
        self.state = State()
        self.events: list[Event] = []
        self.console_ = Console(self.state, self.events, self._send)
        self.pending: Callable[[], Awaitable[Reply]] | None = None
        self.panel_live: Callable[[], Text] | None = None
        self.frame = 0
        self.last_interrupt = 0.0
        self.trouble = ""
        self.lines: deque[tuple[str, Text]] = deque(maxlen=1000)  # what the activity list shows
        self.drawn_width = 0

    async def _send(self, op: str, **args: Any) -> dict[str, Any]:
        try:
            return await wire.acall(self.data, op, **args)
        except wire.NotRunning:  # it crashed a moment ago: start it again and repeat once
            await asyncio.to_thread(self.start)
            return await wire.acall(self.data, op, **args)

    # ---- screen --------------------------------------------------------------------

    def compose(self) -> ComposeResult:
        claude, codex, antigravity, opencode = views.CLI_COLOURS.values()
        with Horizontal(id="top"):
            yield Static(Text.assemble(("━┓", claude), (" ┛\n", codex), ("  ●\n", "#ffc64a"), (" ┏", opencode), (" ┗━", antigravity)), id="mark")  # the symbol: four agents and one signal
            yield Static(files("synapse.tui").joinpath("logo.txt").read_text(encoding="utf-8"), id="logo")
            yield Static(id="facts")
        with VerticalScroll(id="agents", can_focus=False):
            yield Static(id="empty")
            yield ItemGrid(id="cards", min_column_width=28)
        yield Static(id="asks")
        yield RichLog(id="activity", wrap=True, min_width=20)
        yield VerticalScroll(Static(id="panel-text"), id="panel", can_focus=False)
        with Vertical(id="bottom"):
            yield Static(id="hints")
            yield Prompt()
            yield Static(id="status")

    def on_mount(self) -> None:
        self.query_one("#activity", RichLog).can_focus = False
        self.query_one(Prompt).focus()
        self.follow()
        self.set_interval(0.15, self._spin)
        self.set_interval(5, self.redraw)
        self.redraw()

    @work
    async def follow(self) -> None:
        """Receive everything that happens, and reconnect if Synapse was restarted."""
        first = True
        while True:
            try:
                async for message in wire.astream(self.data, "watch", after=self.state.seq):
                    self.trouble = ""
                    lines = []
                    for raw in message["events"]:
                        event = Event.from_wire(raw)
                        self.state.apply(event)
                        self.events.append(event)
                        if line := views.describe(event, self.state):
                            lines.append((views.clock(event.ts), line))
                    for when, line in lines[-200:] if first else lines:
                        self._line(when, line)
                    first = False
                    self.redraw()
                    if self.state.shut_down:
                        self.exit("shut down")
                        return
            except wire.NotRunning:
                pass
            self.trouble = "Synapse stopped unexpectedly. Starting it again…"
            self.redraw()
            try:
                await asyncio.to_thread(self.start)
            except wire.NotRunning as error:
                self.trouble = str(error)
                self.redraw()
            await asyncio.sleep(0.3)

    def redraw(self) -> None:
        s, now = self.state, time.time()
        people = s.present()
        cards = self.query_one("#cards", ItemGrid)
        shown = {c.name: c for c in cards.query(Card)}
        for a in people:
            if a.code not in shown:
                shown[a.code] = Card(name=a.code)
                cards.mount(shown[a.code])
            shown[a.code].show(s, a, self.frame, now)
        for code in shown.keys() - {a.code for a in people}:
            shown[code].remove()
        empty = self.query_one("#empty", Static)
        empty.display = not people
        empty.update("No agents yet. Open some with /add claude, /add codex, /add antigravity or /add opencode.")
        facts = Text(no_wrap=True, overflow="ellipsis")
        facts.append(self.root.name, "bold")
        facts.append(f"  {self.root}\n", views.DIM)
        facts.append("Goal  ", views.DIM)
        facts.append((views.one_line(s.goal, 200) or "none yet, set one with /goal") + "\n", "" if s.goal else views.DIM)
        count = lambda *what: sum(t.status in what and not t.job for t in s.tasks.values())  # noqa: E731
        facts.append(f"{len(people)} agent{'' if len(people) == 1 else 's'}   {count('active', CHECKING)} in progress   {count(QUEUED)} waiting   {count('passed', 'in review')} to merge   {count('done')} done", views.DIM)
        self.query_one("#facts", Static).update(facts)
        asks = [a for a in s.asks.values() if not workflow.over(s, a)]
        way = Text(no_wrap=True, overflow="ellipsis")
        for a in asks[-4:]:
            way.append("\n" if way else "")
            way.append_text(views.strip(s, a))
            way.append(f"   {a.id} ", "bold")
            way.append(views.one_line(a.text, 120))
        self.query_one("#asks", Static).update(way)
        self.query_one("#asks").display = bool(asks)
        status = Text(no_wrap=True, overflow="ellipsis")
        if self.trouble:
            status.append(self.trouble, views.STATE_COLOURS[HELD])
        elif s.approvals:
            status.append(f"{len(s.approvals)} waiting for you: /approvals", f"bold {views.STATE_COLOURS[WAITING]}")
        else:
            status.append("/help shows every command   /quit closes this window, agents keep working")
        self.query_one("#status", Static).update(status)
        if self.panel_live:
            self.query_one("#panel-text", Static).update(self.panel_live())

    def _spin(self) -> None:
        busy = [a for a in self.state.present() if self.state.status_of(a) == WORKING]
        if busy:
            self.frame += 1
            shown = {c.name: c for c in self.query(Card)}
            for a in busy:
                if a.code in shown:
                    shown[a.code].show(self.state, a, self.frame, time.time())

    # ---- typing ----------------------------------------------------------------------

    def on_text_area_changed(self) -> None:
        prompt = self.query_one(Prompt)
        found = self.console_.suggestions(prompt.text) if prompt.text else []
        out = Text(no_wrap=True, overflow="ellipsis")
        for i, (line, note) in enumerate(found[:6]):
            out.append(("\n" if i else "") + f"{line.strip().split(' ')[-1]:<24}", "bold" if i == 0 else "")
            out.append(note, views.DIM)
        if len(found) > 6:
            out.append(f"\n{len(found) - 6} more", views.DIM)
        self.query_one("#hints", Static).update(out)

    def on_prompt_complete(self) -> None:
        prompt = self.query_one(Prompt)
        found = self.console_.suggestions(prompt.text)
        if found:
            prompt.set_text(found[0][0])

    async def on_prompt_sent(self, message: Prompt.Sent) -> None:
        text = message.text
        if self.pending:
            confirmed, self.pending = self.pending, None
            if text.lower() in ("y", "yes"):
                await self._show(await self._safely(confirmed()))
            else:
                self._say(Text("Nothing was changed.", style=views.DIM))
            return
        await self._show(await self._safely(self.console_.run(text)))

    async def _safely(self, reply: Awaitable[Reply]) -> Reply:
        try:
            return await reply
        except Exception as problem:  # the interface must survive anything
            return Reply(Text(f"That did not work: {problem}", style=views.STATE_COLOURS[HELD]))

    async def _show(self, reply: Reply) -> None:
        if reply.action == "quit":
            self.exit("closed")
        elif reply.action == "clear":
            self.lines.clear()
            self.query_one("#activity", RichLog).clear()
        elif reply.title:
            self.panel_live = reply.live
            panel = self.query_one("#panel", VerticalScroll)
            panel.border_title, panel.border_subtitle = reply.title, "Esc closes"
            self.query_one("#panel-text", Static).update(reply.text)
            panel.display, self.query_one("#activity").display = True, False
            panel.scroll_home(animate=False)
        elif reply.text:
            self.action_close_panel()
            self._say(reply.text if isinstance(reply.text, Text) else Text(reply.text))
        self.pending = reply.confirm

    def _say(self, text: Text) -> None:
        self._line("", text)

    def _line(self, when: str, text: Text) -> None:
        self.lines.append((when, text))
        self._write(when, text)

    def _write(self, when: str, text: Text) -> None:
        """The time on the left, and long text wrapped neatly beside it."""
        log = self.query_one("#activity", RichLog)
        width = log.scrollable_content_region.width or self.drawn_width
        if not width:
            return  # nothing is on screen yet; _rewrap draws all lines once it is
        row = Table.grid(padding=(0, 2, 0, 0))
        row.add_column(width=5, style=views.DIM)
        row.add_column(ratio=1)
        row.add_row(when, text)
        log.write(row, width=width, expand=True)

    def on_resize(self) -> None:
        self.call_after_refresh(self._rewrap)

    def _rewrap(self) -> None:
        log = self.query_one("#activity", RichLog)
        width = log.scrollable_content_region.width
        if width > 0 and width != self.drawn_width:
            self.drawn_width = width
            log.clear()
            for when, text in list(self.lines)[-300:]:
                self._write(when, text)

    # ---- keys --------------------------------------------------------------------------

    def action_close_panel(self) -> None:
        self.panel_live = None
        self.query_one("#panel").display, self.query_one("#activity").display = False, True

    def action_page(self, direction: int) -> None:
        panel = self.query_one("#panel", VerticalScroll)
        target = panel if panel.display else self.query_one("#activity", RichLog)
        target.scroll_page_down() if direction > 0 else target.scroll_page_up()

    def action_interrupt(self) -> None:
        prompt = self.query_one(Prompt)
        if prompt.text:
            prompt.text = ""
        elif time.monotonic() - self.last_interrupt < 2:
            self.exit("closed")
        else:
            self.last_interrupt = time.monotonic()
            self._say(Text("Press Ctrl+C again to close this window. Agents keep working.", style=views.DIM))
