"""Answers the CLIs' hooks: joining, permission for each tool call, and holding a session until there is work."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from synapse.agents import tool
from synapse.agents.adapters import ADAPTERS
from synapse.agents.signals import COMMAND, Answer, Signal
from synapse.core import texts
from synapse.core.kernel import Refused
from synapse.core.settings import value
from synapse.core.state import ACTIVE, Agent
from synapse.host import processes
from synapse.host.gate import Gate, inside, real

if TYPE_CHECKING:
    from synapse.host.service import Service

_WELCOME = (
    "This session is now connected to Synapse as {}. Reply with one short sentence that says so and end your turn. "
    "Tasks will arrive by themselves; do nothing until then."
)
_TYPED = re.compile(r"""^\s*["']?/?synapse\s+(join|status|pause|resume|takeover|leave)\b[ \t]*([^\n"']*)""", re.I)


class Hooks:
    def __init__(self, service: Service) -> None:
        self.service = service
        self.gate = Gate(service.root, service.handle, self.merged)
        self.folder = service.data / "sessions"
        self.going_on: set[str] = set()  # sessions that were just given something at the end of a turn

    # ---- the list of joined sessions, which the helper looks at first --------------------------

    def mark(self) -> None:
        """One empty file per joined session. Every other session is left completely alone."""
        self.folder.mkdir(exist_ok=True)
        want = {a.session for a in self.service.kernel.state.present() if a.session and not a.closed and not a.simulated}
        if self.service.kernel.state.shut_down:
            want = set()
        for path in self.folder.iterdir():
            if path.name not in want:
                path.unlink(missing_ok=True)
        for session in want:
            (self.folder / session).touch()

    # ---- one hook call ---------------------------------------------------------------------------

    async def answer(self, cli: str, event: str, pid: int, text: Any, hold: Callable[[str], Awaitable[str | None]]) -> str:
        """What the CLI is told, in its own words. ``hold`` waits until there is something for a session to do."""
        adapter = ADAPTERS[cli]
        try:
            raw = json.loads(text) if isinstance(text, bytes) else text
        except ValueError:
            return ""
        signal: Signal | None = adapter.read(event, raw)
        if not signal or not re.fullmatch(r"[\w.-]{1,190}", signal.session):
            return adapter.write(event, Answer())
        try:
            reply = await getattr(self, "_" + signal.kind)(cli, signal, pid, hold)
        except Refused as error:
            reply = Answer("no" if signal.kind == "tool" else "tell", str(error)) if signal.kind != "end" else Answer()
        return adapter.write(event, reply)

    def _agent(self, signal: Signal) -> Agent | None:
        return self.service.kernel.by_session(signal.session)

    async def _prompt(self, cli: str, signal: Signal, pid: int, hold: Any) -> Answer:
        a = self._agent(signal)
        if signal.session in self.going_on:  # Antigravity: this turn was started by Synapse, not by you
            self.going_on.discard(signal.session)
            if a and not a.closed and not a.opening:  # otherwise its CLI has started again, and this is its first prompt
                return self._news(a)
        typed = _TYPED.match(signal.text)
        if typed:
            word, rest = typed[1].lower(), typed[2].strip()
            if word == "join":
                return await self._join(cli, signal, pid, rest)
            if not a:
                return Answer("tell", "This session is not connected to Synapse. Tell the user to type: synapse join")
            return Answer("tell", self._said(a, word))
        if a:
            self.service.handle("with_you", {"session": signal.session})
            if a.stopped:
                return Answer()
            return self._news(a)
        return Answer()

    async def _join(self, cli: str, signal: Signal, pid: int, rest: str) -> Answer:
        if signal.folder and not inside(real(signal.folder), real(str(self.service.root))):
            return Answer()  # another project, reached through your own settings file
        a = self._agent(signal)
        code, _, role = rest.partition(" ") if re.match(r"\S+-\d{4}\b", rest) else ("", "", rest)
        if a and a.code == code and not a.closed and not a.opening:  # a new window is recognised as soon as it starts
            return Answer("tell", _WELCOME.format(a.code))
        if a and not a.closed and not a.opening:
            return self._news(a) if cli == "antigravity" else Answer("tell", f"This session is already connected to Synapse as {a.code}. Tell the user, then end your turn.")
        role = re.sub(r"^as\s+(?:an?\s+)?", "", role.strip(), flags=re.I)
        found = await asyncio.to_thread(processes.owner_of, pid)
        known = self.service.kernel.state.agents.get(code)
        if code and not known:
            return Answer("tell", f"There is no agent called {code}. Tell the user to type: synapse join")
        if known and known.pid and known.opened_by_synapse and processes.running(known.pid, known.born):
            found = (known.pid, known.born)  # the window itself, so that ending it ends everything in it
        model, _, level = ((known.model if known else "") or signal.model).partition("#")
        levels = (known.levels if known else []) or await asyncio.to_thread(ADAPTERS[cli].levels, model)
        reply = self.service.handle(
            "join", {"session": signal.session, "cli": cli, "model": model, "computer": self.service.computer, "effort": level, "levels": levels,
                     "role": role, "code": code or None, "pid": found[0], "born": found[1]}
        )  # fmt: skip
        self.mark()
        return Answer("tell", _WELCOME.format(reply["agent"]), model=self._whole(known) if known else "")

    @staticmethod
    def _whole(a: Agent) -> str:
        """Model and effort, for the CLI that is told while it runs."""
        return ADAPTERS[a.cli].whole(a.model, a.level) if a.cli == "opencode" else a.model

    def _said(self, a: Agent, word: str) -> str:
        do = self.service.handle
        end = "Tell the user in one short sentence, then end your turn."
        if word == "status":
            return f"{texts.status(self.service.kernel.state, a)} Tell this to the user as it is, then end your turn."
        if word == "pause":
            do("pause", {"agents": [a.code]})
            return f"{a.code} takes no new tasks from now on. {end}"
        if word == "takeover":
            do("takeover", {"session": a.session})
            return "The user has control of this session now. Do what they ask. Your Synapse task waits until they type: synapse resume"
        if word == "resume":
            do("hand_back", {"session": a.session})
            t = self.service.kernel.state.tasks.get(a.task or "")
            return f"Synapse has control again. {texts.briefing(self.service.kernel.state, a) if t else end}"
        do("leave", {"session": a.session})
        self.mark()
        return f"This session is no longer connected to Synapse. {end}"

    def _news(self, a: Agent | None) -> Answer:
        text = self.service.kernel.news(a.code) if a and not a.stopped else ""
        return Answer("tell", f"Message from Synapse: {text}") if text else Answer()

    async def _tool(self, cli: str, signal: Signal, pid: int, hold: Any) -> Answer:
        a = self._agent(signal)
        if a and signal.call and not a.closed:  # one that has left is an ordinary session again
            if cli == "antigravity" and signal.call.kind == COMMAND and tool.is_call(signal.call.command, self.service.data):
                return Answer("yes")
            s = self.service.kernel.state
            active = bool(a.task and s.tasks[a.task].status == ACTIVE)
            await self.gate.allow(a, signal.call, signal.folder, s.settings, active)
        return Answer()

    async def _ran(self, cli: str, signal: Signal, pid: int, hold: Any) -> Answer:
        a = self._agent(signal)
        if not a:
            return Answer()
        if signal.call and signal.call.kind == COMMAND:
            self.service.handle("ran", {"session": signal.session, "command": signal.call.command, "error": signal.text})
        return Answer() if cli == "antigravity" else self._news(a)  # it hears news before its next step instead

    async def _step(self, cli: str, signal: Signal, pid: int, hold: Any) -> Answer:
        self.going_on.discard(signal.session)  # newer versions of Antigravity go on counting, so that turn has begun
        return self._news(self._agent(signal))

    async def _end(self, cli: str, signal: Signal, pid: int, hold: Callable[[str], Awaitable[str | None]]) -> Answer:
        a = self._agent(signal)
        if not a:
            return Answer()
        if signal.level:
            self.service.handle("runs", {"agent": a.code, "level": signal.level})
        text = await hold(signal.session)
        if text and a.code in self.service.kernel.retold:
            self.service.kernel.retold.discard(a.code)
            return Answer("go on", text, model=self._whole(a))
        if text:
            self.going_on.add(signal.session) if cli == "antigravity" else None
            return Answer("go on", f"{text}\n{tool.explain(self.service.data)}" if cli == "antigravity" else text)
        return Answer()

    async def _started(self, cli: str, signal: Signal, pid: int, hold: Any) -> Answer:
        a = self._agent(signal)
        if not a and cli != "antigravity":
            above = {p for p, _, _ in await asyncio.to_thread(processes.ancestors, pid)}
            a = next((x for x in self.service.kernel.state.present() if x.pid in above and x.cli == cli and not x.closed), None)
            if a:  # the same window, but a new conversation
                self.service.handle("moved", {"agent": a.code, "session": signal.session})
                self.mark()
        if a and signal.source != "startup":
            return Answer("tell", texts.briefing(self.service.kernel.state, a))
        return Answer()

    async def _closed(self, cli: str, signal: Signal, pid: int, hold: Any) -> Answer:
        a = self._agent(signal)
        if a:
            self.service.handle("closed", {"agent": a.code, "asked": self.service.over.is_set()})
            self.mark()
        return Answer()

    async def _limit(self, cli: str, signal: Signal, pid: int, hold: Any) -> Answer:
        if self._agent(signal):
            self.service.handle("limit", {"session": signal.session, "why": signal.text})
        return Answer()

    async def _permission(self, cli: str, signal: Signal, pid: int, hold: Any) -> Answer:
        a = self._agent(signal)
        if a and signal.call and a.opened_by_synapse and not a.with_you and value(self.service.kernel.state.settings, "edits") == "allow":
            return Answer("yes")  # an edit in its own copy, which the gate has just checked
        if a:
            self.service.handle("permission", {"session": signal.session, "what": signal.text})
        return Answer()

    async def merged(self, agent: str, limit: float = 120) -> None:
        """Wait until nothing is being merged into this agent's workspace."""
        state = self.service.kernel.state
        for _ in range(int(limit / 0.05)):
            t = state.tasks.get(state.agents[agent].task or "")
            if not t or not t.takein or t.status != ACTIVE:
                return
            await asyncio.sleep(0.05)
        raise Refused("Your copy is still being updated. Try again in a minute.")

