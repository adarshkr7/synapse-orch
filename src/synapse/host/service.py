"""The background process: one per project. It owns the kernel and does the slow work beside it.

Started by ``synapse``; run by hand with ``python -m synapse.host.service FOLDER``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import secrets
import sys
import time
import traceback
from pathlib import Path
from typing import Any

from synapse import __version__
from synapse.agents.link import TOOLS, arguments
from synapse.core import effort as efforts
from synapse.core import workflow
from synapse.core.kernel import Kernel, Refused
from synapse.core.log import CorruptLog, Event, EventLog
from synapse.core.settings import value
from synapse.core.state import ACTIVE, ASSIGNED
from synapse.host import places, processes, records, scan, wire
from synapse.host.demo import DemoWork
from synapse.host.envfiles import HOW, EnvFiles
from synapse.host.hooks import Hooks
from synapse.host.work import RealWork, Work


_WORDS = ("text", "summary", "done_when", "why", "result", "reason", "what", "problem", "evidence")


class Service:
    def __init__(self, root: Path, data: Path, demo: bool = False) -> None:
        self.root, self.data, self.demo = root, data, demo
        self.secret = secrets.token_hex(16)
        self.kernel = Kernel(
            EventLog(data / "events.db"), time.time, lambda: secrets.token_hex(4), lambda: 1000 + secrets.randbelow(9000)
        )
        self.kernel.listeners.append(self._publish)
        self.talk = records.Conversation()
        if not demo:
            self.talk.add(list(self.kernel.log.read(0)))
            self.kernel.listeners.append(self.talk.add)
        self.over = asyncio.Event()
        self.work: Work = DemoWork(self) if demo else RealWork(self)
        self.env = self.work.spaces.env if isinstance(self.work, RealWork) else EnvFiles(root, data)
        self.hooks = Hooks(self)
        self.awake = processes.KeepAwake()
        self.watchers: set[asyncio.Queue[list[Event] | None]] = set()
        self.listening: dict[str, asyncio.Future[str]] = {}  # agent -> its session, held until there is work
        self._tell_you: list[str] = []

    # ---- requests -----------------------------------------------------------------

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            line = await reader.readline()
            if not line:
                return
            if line.startswith(b"hook "):
                await self._hook(line, reader, writer)
                return
            message = json.loads(line)
            if not secrets.compare_digest(str(message.get("secret", "")), self.secret):
                return  # not one of ours, so it gets no answer at all
            op, args = message["op"], message.get("args", {})
            try:
                if op == "watch":
                    await self._watch(writer, **args)
                elif op == "next":
                    text = await self._next(reader, **args)
                    if text is not None:
                        writer.write(wire.pack({"text": text}))
                elif op == "hook":
                    writer.write(wire.pack({"answer": json.loads(await self._answer(reader, **args) or "{}")}))
                else:
                    writer.write(wire.pack(await self.ask(op, args)))
            except Refused as error:
                writer.write(wire.pack({"refused": str(error)}))
            await writer.drain()
        except (ConnectionError, ValueError, asyncio.IncompleteReadError):
            pass
        except Exception:
            traceback.print_exc()
        finally:
            writer.close()

    def handle(self, op: str, args: dict[str, Any]) -> dict[str, Any]:
        if op == "hello":
            return {"version": __version__, "pid": os.getpid(), "root": str(self.root), "demo": self.demo, "ending": self.over.is_set()}
        if any(k in args for k in _WORDS):  # what an agent wrote could contain a value from .env, and everything is written down
            args = {k: self.env.redact(v) if k in _WORDS and isinstance(v, str) else v for k, v in args.items()}
        try:
            reply = self.kernel.handle(op, args)
        finally:
            self.follow_up()
        if op == "shut_down":
            self.over.set()
        return reply

    async def ask(self, op: str, args: dict[str, Any]) -> dict[str, Any]:
        """A request that may have to wait for slow work before it can be answered."""
        if op == "open":
            return await self._open_new(**args)
        if op == "whoami":
            return self._who(**args)
        if op == "use":
            return await self._use(**args)
        if op == "sessions":
            now = {a.session: a.pid for a in self.kernel.state.present() if a.session and a.cli == "opencode" and not a.closed}
            above = {p for p, _, _ in await asyncio.to_thread(processes.ancestors, args["pid"])}  # slow, and others may join meanwhile
            return {"sessions": [session for session, pid in now.items() if pid in above]}
        if op == "issue":
            if not isinstance(self.work, RealWork):
                raise Refused("The demo has no GitHub.")
            return await self.work.issue(**args)
        if op == "show":
            if not isinstance(self.work, RealWork):
                raise Refused("The agents of the demo are simulated, so they have no windows.")
            return await self.work.show(**args)
        if op == "save":
            if not isinstance(self.work, RealWork):
                raise Refused("The demo keeps no records.")
            self.work.recorded_seq, self.work.recorded_at = -1, -1e9
            await records.keep(self.work)
            s = self.kernel.state
            if any(x.kind == "records" for x in s.approvals.values()):
                return {"text": "This repository is public, so look at the records first. See /approvals."}
            where = f"pull request #{s.records_pr}" if s.records_pr else "the branch synapse/records" if value(s.settings, "records") == "repo" else str(self.data / "records")
            return {"text": f"The records are up to date in {where}."}
        if op.startswith("env"):
            return await self._env(op, **args)
        if op == "answer" and (scan.in_text(text := str(args.get("text"))) or self.env.redact(text) != text):
            raise Refused("That looks like a key or password, and answers are kept in the history. Put it in .env instead, and choose what agents get with /env.")
        if op == "lesson" and (scan.in_text(text := str(args.get("text"))) or self.env.redact(text) != text):
            raise Refused("That looks like a key or password. A lesson is read by everyone, so leave it out.")
        if op == "variable" and (file := await asyncio.to_thread(self.env.gives, str(args.get("name")))):
            return {"text": f"{args['name']} is already in {file} in your copy."}
        if op == "finish" and isinstance(self.work, RealWork) and (marks := await self.work.marks_left(str(args.get("agent")))):
            raise Refused(f"There are still conflict marks in {', '.join(marks)}. Resolve them first.")
        reply = self.handle(op, args)
        for _ in range(5):
            if not reply.get("merging"):
                break
            t = next((t for t in self.kernel.state.tasks.values() if t.takein and t.status == ACTIVE and (t.code == args.get("code") or t.agent == args.get("agent"))), None)
            if t and t.agent:
                await self.hooks.merged(t.agent)
            reply = self.handle(op, args)  # the same request again gives the full answer now
        if op == "report" and isinstance(self.work, RealWork):
            self._saving = asyncio.create_task(self.work.save_progress(str(args.get("agent"))))
        return reply

    async def _env(self, op: str, file: str = "", name: str = "", value: str = "", how: str = "", which: str = "real") -> dict[str, Any]:
        """Your .env files. Only the interfaces use this; values are not passed on to the kernel, which writes everything down."""
        env, said = self.env, ""
        if op == "env":
            return {"files": await asyncio.to_thread(env.overview)}
        if not file:
            file = await asyncio.to_thread(env.find, name)
            name = name.rpartition(":")[2]
        if op == "env_value":
            return {"value": await asyncio.to_thread(env.value, file, name, which)}
        if op == "env_set":
            said = await asyncio.to_thread(env.set, file, name, value)
        elif op == "env_remove":
            await asyncio.to_thread(env.remove, file, name)
        elif op == "env_give":
            await asyncio.to_thread(env.give, file, name, how)
        elif op == "env_test":
            await asyncio.to_thread(env.give, file, name, "test", value)
        else:
            raise Refused(f"unknown request {op!r}")
        what = {"env_set": f"You changed {name} in {file}.", "env_remove": f"You removed {name} from {file}."}.get(op) or f"Agents now get {HOW[how or 'test']} for {name}."
        self.handle("tell", {"text": what})
        await self.work.env_changed()
        return {"text": f"{what} {said}".strip()}

    def _who(self, pids: list[int]) -> dict[str, Any]:
        """The agent whose window has one of these processes in it."""
        s = self.kernel.state
        for a in s.present():
            if a.pid in pids and not a.closed:
                if not a.task:
                    raise Refused("You have no task at the moment. End your turn; tasks arrive by themselves.")
                return {"agent": a.code, "attempt": s.tasks[a.task].attempt}
        raise Refused("This only works inside a session that is connected to Synapse.")

    async def _use(self, session: str, name: str, given: dict[str, Any]) -> dict[str, Any]:
        """One of the agents' tools, called by OpenCode's plugin, which knows the session but not the agent."""
        a = self.kernel.by_session(session)
        if not a or name not in {t["name"] for t in TOOLS}:
            raise Refused("This session is not connected to Synapse.")
        args = arguments(name, given)
        if name != "accept":
            if not a.task:
                raise Refused("You have no task at the moment. End your turn; tasks arrive by themselves.")
            args |= {"agent": a.code, "attempt": self.kernel.state.tasks[a.task].attempt}
        try:
            return await self.ask(name, args)
        except TypeError as error:
            raise Refused(f"Something is missing: {error}") from None

    async def _open_new(self, cli: str, model: str = "", count: int = 1, role: str = "", effort: str = "") -> dict[str, Any]:
        from synapse.agents.adapters import ADAPTERS, NAMES

        cli = NAMES.get(cli.lower(), cli.lower())
        if cli not in ADAPTERS:
            raise Refused(f"I don't know {cli}. Choose {', '.join(ADAPTERS)}.")
        if not 1 <= count <= 8:
            raise Refused("Between 1 and 8 at a time.")
        if not self.demo:
            from synapse.agents.connect import Connector

            if not ADAPTERS[cli].program():
                raise Refused(f"{ADAPTERS[cli].NAME} is not installed on this computer.")
            if cli not in Connector(self.root, self.data).connected:
                raise Refused(f"{ADAPTERS[cli].NAME} is not connected to this project yet. Run in your terminal: synapse connect")
            if model and cli == "opencode":
                try:
                    model = await asyncio.to_thread(ADAPTERS[cli].full_name, model)
                except ValueError as error:
                    raise Refused(str(error)) from None
            model, _, variant = (model or ADAPTERS[cli].default_model()).partition("#")
            effort, levels = effort or variant, await asyncio.to_thread(ADAPTERS[cli].levels, model)
        else:
            model = model or {"claude": "opus", "codex": "gpt", "antigravity": "gemini", "opencode": "anthropic/claude-sonnet"}[cli]
            levels = ["low", "medium", "high", "xhigh", "max"]
        effort = "" if effort == efforts.DEFAULT else effort
        if effort and effort not in levels:
            if not levels and not model:
                raise Refused(f"With {ADAPTERS[cli].NAME}, the levels of effort depend on the model, so name one too.")
            raise Refused(f"{model or ADAPTERS[cli].NAME} has no effort level {effort}. " + (f"It can be {', '.join(levels)}." if levels else "It has none to choose from."))
        found = [self.handle("open", {"cli": cli, "model": model, "computer": self.computer, "role": role, "simulated": self.demo, "effort": effort, "levels": levels})["agent"] for _ in range(count)]
        return {"opened": count, "agents": found}

    async def _hook(self, line: bytes, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """``hook SECRET CLI EVENT PID LENGTH`` and then the CLI's own words. The answer is exactly what to print."""
        _, secret, cli, event, pid, length = line.decode().split()
        if not secrets.compare_digest(secret, self.secret):
            return
        answer = (await self._answer(reader, cli, event, int(pid), await reader.readexactly(int(length)))).encode()
        writer.write(f"{len(answer)}\n".encode() + answer)
        await writer.drain()

    async def _answer(self, reader: asyncio.StreamReader, cli: str, event: str, pid: int, raw: Any) -> str:
        async def hold(session: str) -> str | None:
            return await self._next(reader, session)

        return await self.hooks.answer(cli, event, pid, raw, hold)

    def follow_up(self) -> None:
        """After any change: tell the sessions that have something to hear, and start the work that is needed."""
        for code, session in list(self.listening.items()):
            if not session.done() and (text := self.kernel.message_for(code)) is not None:
                session.set_result(text)
        self.work.look()

    async def _next(self, reader: asyncio.StreamReader, session: str) -> str | None:
        """An agent's turn has ended. Hold it here until there is something to do."""
        code = self.kernel.arrive(session)
        older = self.listening.pop(code, None)
        if older and not older.done():
            older.set_result("")
        mine = self.listening[code] = asyncio.get_running_loop().create_future()
        self.follow_up()
        gone = asyncio.create_task(reader.read(1))
        try:
            await asyncio.wait({mine, gone}, return_when=asyncio.FIRST_COMPLETED)
            if mine.done():
                return mine.result()
            self.kernel.here.discard(code)  # the session was interrupted while it waited
            return None
        finally:
            gone.cancel()
            if self.listening.get(code) is mine:
                del self.listening[code]

    async def _watch(self, writer: asyncio.StreamWriter, after: int = 0) -> None:
        """Everything that has happened, then everything that happens. This is all the interface needs."""
        queue: asyncio.Queue[list[Event] | None] = asyncio.Queue()
        batch = []
        for event in self.kernel.log.read(after):
            batch.append(event)
            if len(batch) >= 500 and event.kind != "synapse.shut_down":  # whoever reads that last would leave, but it is history here
                queue.put_nowait(batch)
                batch = []
        queue.put_nowait(batch)
        self.watchers.add(queue)
        try:
            while (events := await queue.get()) is not None:
                writer.write(wire.pack({"events": [e.to_wire() for e in events], "now": time.time()}))
                await writer.drain()
        finally:
            self.watchers.discard(queue)

    def _publish(self, events: list[Event]) -> None:
        for queue in self.watchers:
            queue.put_nowait(events)
        for e in events:
            d = e.data
            if e.kind == "question.asked":
                self._tell_you.append(f"{d['agent']} asks: {d['text']}")
            elif e.kind == "needs_you":
                self._tell_you.append(d["text"])
            elif e.kind == "task.held" and d.get("ask", True):
                self._tell_you.append(f"{d['id']} is on hold: {d['why']}")
            elif e.kind == "agent.closed" and d.get("lost"):
                self._tell_you.append(f"{d['code']} stopped, because its window was closed. You can open it again in Synapse.")
            elif e.kind == "agent.permission" and d["what"]:
                self._tell_you.append(f"{d['code']} waits for your permission in its window: {d['what']}")
            elif e.kind == "task.in_review" and not self.demo:
                s = self.kernel.state
                looked = workflow.verdict_on(s, s.tasks[d["id"]])
                self._tell_you.append(f"{d['id']} is ready for you to merge{f', {looked}' if looked else ''}.")
            elif e.kind == "task.done" and (t := self.kernel.state.tasks[d["id"]]).reply and not t.kind:
                self._tell_you.append(f"{t.agent or 'An agent'} replies: {t.reply}")

    def _look_after_you(self) -> None:
        """Notifications, and keeping the laptop awake while agents work."""
        s = self.kernel.state
        waiting, self._tell_you = self._tell_you, []
        if waiting and value(s.settings, "notify") == "on" and not self.demo and "SYNAPSE_QUIET" not in os.environ:
            text = records.private(waiting[0], self.root) if len(waiting) == 1 else f"{len(waiting)} things need you. The first: {records.private(waiting[0], self.root)}"
            asyncio.get_running_loop().run_in_executor(None, processes.notify, f"Synapse: {self.root.name}", text[:240])
        self._seconds = getattr(self, "_seconds", 0) + 1
        if self._seconds % 10 == 1:
            busy = any(t.status in ASSIGNED for t in s.tasks.values()) and value(s.settings, "keep-awake") == "on"
            self.awake.set(busy and not processes.on_battery())

    # ---- life ---------------------------------------------------------------------

    async def _clock(self) -> None:
        last = time.monotonic()
        while True:
            await asyncio.sleep(1)
            now = time.monotonic()
            try:
                self.kernel.tick(now - last)
                for a in list(self.kernel.state.agents.values()):
                    if a.pid and not a.closed and not a.opening and not processes.running(a.pid, a.born):
                        self.kernel.handle("closed", {"agent": a.code, "asked": self.over.is_set()})
                        self.hooks.mark()
                self._look_after_you()
                self.follow_up()
            except Exception:
                traceback.print_exc()
            last = now

    async def run(self) -> None:
        server = await asyncio.start_server(self._serve, "127.0.0.1", 0, limit=wire.LIMIT)
        self.kernel.handle("start", {})
        self.hooks.mark()
        how = {"command": [sys.executable, "-m", "synapse.host.service", str(self.root), *(["--demo"] if self.demo else [])], "cwd": str(places.home())}
        places.write_private(self.data / "start.json", json.dumps(how))
        where = {"port": server.sockets[0].getsockname()[1], "secret": self.secret, "pid": os.getpid()}
        places.write_private(self.data / "address.json", json.dumps(where))
        clock = asyncio.create_task(self._clock())
        if not self.demo:
            from synapse.agents.connect import Connector

            await asyncio.to_thread(Connector(self.root, self.data).refresh)
        await self.work.start()
        self.follow_up()
        await self.over.wait()
        clock.cancel()
        self.awake.set(False)
        self.hooks.mark()  # from now on every session is an ordinary one again
        await self.work.close_all()
        if isinstance(self.work, RealWork):
            try:
                await asyncio.wait_for(records.keep(self.work, now=True), 20)
            except Exception:
                traceback.print_exc()
        (self.data / "address.json").unlink(missing_ok=True)
        for queue in self.watchers:
            queue.put_nowait(None)
        await asyncio.sleep(0.2)  # the last answers leave
        server.close()
        self.kernel.log.close()

    @property
    def computer(self) -> str:
        return platform.node() or "this computer"


def main() -> int:
    parser = argparse.ArgumentParser(prog="synapse.host.service")
    parser.add_argument("root", type=Path)
    parser.add_argument("--demo", action="store_true")
    args = parser.parse_args()
    root = args.root.resolve()
    data = places.data_folder(root)
    only = processes.OnlyOne(data / "service.lock")
    if not only.take():
        return 0  # another one is already running, which is just as good
    try:
        service = Service(root, data, args.demo)
    except CorruptLog as error:
        print(f"The history is damaged: {error}", file=sys.stderr)
        return 1
    asyncio.run(service.run())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
