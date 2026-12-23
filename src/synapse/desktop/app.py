"""What the page may ask for, and which screen it shows. Everything else stays out of its reach."""

from __future__ import annotations

import asyncio
import inspect
import json
import threading
import webbrowser
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any, Protocol

from synapse.agents.adapters import ALL
from synapse.core.kernel import Refused
from synapse.core.state import State
from synapse.desktop import picture, project
from synapse.desktop.session import Session
from synapse.host import places, wire
from synapse.tui import views
from synapse.tui.commands import Console

THEMES = ("system", "light", "dark")
SURFACES = ("glass", "solid")
LAYOUTS = ("full", "compact")
TONES = ("graphite", "petrol", "midnight")
# The only functions that the page can call.
CALLS = (
    "run", "confirm", "suggest", "look", "history", "open_agents", "leave_closed", "levels", "configure", "open_pull_request", "theme", "tone", "surface", "layout", "about",
    "env", "env_value", "env_set", "env_remove", "env_give", "env_test",
    "choose_folder", "open_project", "open_demo", "leave_project", "setup", "connect", "again", "close",
)  # fmt: skip


class Shell(Protocol):
    """What only the window can do."""

    def choose_folder(self) -> str | None: ...
    def title(self, text: str) -> None: ...
    def theme(self, name: str) -> None: ...
    def close(self) -> None: ...


class BadCall(Exception):
    """The page asked for something that does not exist."""


class Preferences:
    """Dark or light, its colour, glass or solid, compact or not, and the size of the window. Nothing about projects."""

    def __init__(self) -> None:
        self._path = places.home() / "desktop.json"
        try:
            found = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            found = {}
        found = found if isinstance(found, dict) else {}
        self.theme = found.get("theme") if found.get("theme") in THEMES else "system"
        self.surface = found.get("surface") if found.get("surface") in SURFACES else "glass"
        self.tone = found.get("tone") if found.get("tone") in TONES else TONES[0]
        self.layout = found.get("layout") if found.get("layout") in LAYOUTS else "full"
        size = found.get("size")
        self.size = size if isinstance(size, list) and len(size) == 2 and all(isinstance(x, int) and 300 < x < 20000 for x in size) else [1240, 800]
        self.maximised = found.get("maximised") is True

    def save(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(json.dumps({"theme": self.theme, "tone": self.tone, "surface": self.surface, "layout": self.layout, "size": self.size, "maximised": self.maximised}), encoding="utf-8", newline="\n")
        except OSError:
            pass  # it is only a preference


class App:
    def __init__(self, shell: Shell, preferences: Preferences | None = None) -> None:
        self.shell, self.preferences = shell, preferences or Preferences()
        self.loop = asyncio.new_event_loop()
        self.session: Session | None = None
        self.screen: dict[str, Any] = {"name": "start", "recent": []}
        self.listener: Callable[[dict[str, Any]], None] | None = None  # the page, once it listens
        self._work: asyncio.Task[None] | None = None
        self._root, self._extra = Path(), ()
        self._skipped: set[Path] = set()  # nothing to connect there, and you know it
        self._titled = ""
        self._thread = threading.Thread(target=self._run, name="synapse-desktop", daemon=True)

    # ---- life -----------------------------------------------------------------------

    def _run(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def begin(self, root: Path | None, demo: bool) -> None:
        self._thread.start()
        if demo and not root:
            self.submit(self.open_demo())
        elif root:
            self.submit(self._open(root, ("--demo",) if demo else ()))
        else:
            self.submit(self._start_screen())

    def end(self) -> None:
        self.loop.call_soon_threadsafe(self.loop.stop)
        self._thread.join(3)

    def submit(self, work: Coroutine[Any, Any, Any]) -> Any:
        return asyncio.run_coroutine_threadsafe(work, self.loop)

    # ---- the page ---------------------------------------------------------------------

    async def listen(self, listener: Callable[[dict[str, Any]], None]) -> None:
        """The page is there, or there again. It gets everything once, then only what changes."""
        self.listener = listener
        self._tell({"screen": self.screen})
        if self.session and self.session.ready:
            self._tell(self.session.whole())

    def unlisten(self, listener: Callable[[dict[str, Any]], None]) -> None:
        if self.listener is listener:
            self.listener = None

    def _tell(self, message: dict[str, Any]) -> None:
        if "all" in message:
            self.screen = {"name": "project"}
        elif "screen" in message:
            self.screen = message["screen"]
        self._title()
        if self.listener:
            self.listener(message)

    def _show(self, name: str, **more: Any) -> None:
        self._tell({"screen": {"name": name, **more}})

    def _title(self) -> None:
        """How many things need you is in the title, so you see it in the taskbar too."""
        text = "Synapse"
        if self.session and self.session.ready:
            s = self.session.state
            count = len(s.approvals) + sum(bool(a.permission) for a in s.present())
            text = f"({count}) {self.session.root.name} – Synapse" if count else f"{self.session.root.name} – Synapse"
        if text != self._titled:
            self._titled = text
            self.shell.title(text)

    async def call(self, name: str, args: dict[str, Any]) -> Any:
        """One call from the page. Only listed functions, only with arguments of the right type."""
        if name not in CALLS:
            raise BadCall(f"there is no function {name!r}")
        function = getattr(self, name)
        wanted = inspect.signature(function, eval_str=True)
        try:
            given = wanted.bind(**args).arguments
        except TypeError as error:
            raise BadCall(f"{name}: {error}") from None
        for key, value in given.items():
            if type(value) is not wanted.parameters[key].annotation:
                raise BadCall(f"{name}: {key} has the wrong type")
        return await function(**args)

    def _project(self) -> Session:
        if not self.session or not self.session.ready:
            raise Refused("No project is open yet.")
        return self.session

    # ---- calls: working in a project ------------------------------------------------------

    async def run(self, line: str) -> dict[str, Any]:
        reply = await self._project().run(line)
        if reply["action"] == "quit":
            self.shell.close()
        return reply

    async def confirm(self, number: int, yes: bool) -> dict[str, Any]:
        return await self._project().confirm(number, yes)

    async def suggest(self, line: str) -> list[list[str]]:
        return self._project().suggest(line)

    async def look(self, kind: str, of: str) -> list[Any] | None:
        return self._project().look(kind, of)

    async def history(self, what: str, before: int) -> dict[str, Any]:
        return self._project().history(what, before)

    async def open_agents(self, cli: str, model: str, count: int, role: str, effort: str = "") -> dict[str, Any]:
        return await self._project().open_agents(cli, model, count, role, effort)

    async def leave_closed(self, agents: str) -> dict[str, Any]:
        """You have read that they stopped, and that is fine."""
        return await self._project().leave_closed(agents)

    async def levels(self, cli: str, model: str) -> list[str]:
        """The levels of effort of a model, before an agent with it exists."""
        from synapse.agents.adapters import ADAPTERS

        if "--demo" in self._project().extra:
            return ["low", "medium", "high", "xhigh", "max"]
        a = ADAPTERS[cli] if cli in ADAPTERS else None
        return await asyncio.to_thread(lambda: a.levels(model or a.default_model())) if a else []

    async def configure(self, name: str, value: str) -> dict[str, Any]:
        return await self._project().configure(name, value)

    async def env(self) -> list[dict[str, Any]]:
        """The .env files: names and choices, never a value."""
        return (await self._project().env("env"))["files"]

    async def env_value(self, file: str, name: str, which: str) -> str:
        """The only way in which a value gets to the page: you clicked on this one."""
        if which not in ("real", "test"):
            raise BadCall("env_value: which is real or test")
        return (await self._project().env("env_value", file=file, name=name, which=which))["value"]

    async def env_set(self, file: str, name: str, value: str) -> str:
        return (await self._project().env("env_set", file=file, name=name, value=value))["text"]

    async def env_remove(self, file: str, name: str) -> str:
        return (await self._project().env("env_remove", file=file, name=name))["text"]

    async def env_give(self, file: str, name: str, how: str) -> str:
        return (await self._project().env("env_give", file=file, name=name, how=how))["text"]

    async def env_test(self, file: str, name: str, value: str) -> str:
        return (await self._project().env("env_test", file=file, name=name, value=value))["text"]

    async def open_pull_request(self, task: str) -> bool:
        """The page names a task. The address comes from the state, and only https leaves the app."""
        t = self._project().state.tasks.get(task)
        address = picture.link(t) if t else ""
        if address:
            await asyncio.to_thread(webbrowser.open, address)
        return bool(address)

    async def about(self) -> dict[str, Any]:
        """What never changes while the app runs."""
        from synapse.agents.adapters import ADAPTERS

        return {
            "help": picture.lines((await Console(State(), [], wire.acall).run("/help")).text, State()),
            "clis": [{"cli": cli, "name": a.NAME, "models": a.MODELS} for cli, a in ADAPTERS.items() if cli in views.CLI_COLOURS],
        }  # fmt: skip

    async def theme(self, name: str) -> None:
        if name in THEMES:
            self.preferences.theme = name
            self.preferences.save()
            self.shell.theme(name)

    async def tone(self, name: str) -> None:
        if name in TONES:
            self.preferences.tone = name
            self.preferences.save()
            self.shell.theme(self.preferences.theme)  # the title bar has the same colour

    async def surface(self, name: str) -> None:
        if name in SURFACES:
            self.preferences.surface = name
            self.preferences.save()

    async def layout(self, name: str) -> None:
        if name in LAYOUTS:
            self.preferences.layout = name
            self.preferences.save()

    # ---- calls: choosing a project -----------------------------------------------------------

    async def _start_screen(self, said: str = "") -> None:
        found = await asyncio.to_thread(project.recent)
        self._show("start", recent=found, said=said)

    async def choose_folder(self) -> None:
        found = await asyncio.to_thread(self.shell.choose_folder)
        if found:
            await self._open(places.project_root(found), ())

    async def open_project(self, id: str) -> None:
        """Only a project from the list. The page cannot name a folder of its own."""
        for p in await asyncio.to_thread(project.recent, 1000):
            if p["id"] == id:
                return await self._open(Path(p["root"]), ("--demo",) if p["demo"] else ())
        await self._start_screen("That project is not there any more.")

    async def open_demo(self) -> None:
        async def first_agents(session: Session) -> None:
            if not session.state.agents:
                for cli in ("claude", "codex", "antigravity", "opencode"):
                    await wire.acall(session.data, "open", cli=cli)

        root = places.home() / "demo"
        root.mkdir(parents=True, exist_ok=True)
        await self._open(root, ("--demo",), first_agents)

    async def leave_project(self) -> None:
        """Back to the list. The project itself goes on."""
        await self._stop_following()
        await self._start_screen()

    async def again(self) -> None:
        """Start Synapse once more in the same project, after a shutdown or a failed start."""
        await self._open(self._root, self._extra)

    async def close(self) -> None:
        self.shell.close()

    async def _stop_following(self) -> None:
        work, self._work, self.session = self._work, None, None
        if work:
            work.cancel()
            await asyncio.gather(work, return_exceptions=True)

    async def _open(self, root: Path, extra: tuple[str, ...], first: Callable[[Session], Coroutine[Any, Any, None]] | None = None) -> None:
        await self._stop_following()
        self._root, self._extra = root, extra
        if not extra and await self._first_start(root):
            return
        self._show("opening", project=root.name, read=0)
        self.session = Session(root, extra, self._tell, first)
        self._work = asyncio.create_task(self._follow(self.session))

    async def _follow(self, session: Session) -> None:
        try:
            await session.follow()
        except asyncio.CancelledError:
            raise
        except Exception as problem:  # it could not start, or its history needs a newer Synapse
            self.session = None
            self._show("problem", project=session.root.name, text=str(problem))
            return
        self.session = None
        self._show("ended", project=session.root.name)

    # ---- calls: a first start --------------------------------------------------------------------

    async def _first_start(self, root: Path, said: str = "") -> bool:
        """Show the next step, if one is left."""
        self._show("setup", project=root.name, root=str(root), step="looking")
        step = await asyncio.to_thread(project.next_step, root)
        if not step or (step["step"] == "connect" and root in self._skipped):
            return False
        self._show("setup", project=root.name, root=str(root), said=said, **step)
        return True

    async def setup(self, step: str, yes: bool, leave_out_large: bool, with_secrets: bool) -> None:
        """Your answer to the step that is on the screen. A no leads back to the list, except for connecting."""
        root, now = self._root, self.screen
        if now.get("name") != "setup" or now.get("step") != step:
            return
        said = ""
        if step == "connect":
            told = await asyncio.to_thread(project.connect, root, yes) if now["found"] else []
            self._skipped.add(root)
            if told:
                self._show("setup", project=root.name, root=str(root), step="connected", told=told)
                return
        elif step in ("repository", "commit"):
            if not yes:
                return await self._start_screen("Nothing was changed.")
            work = (project.create_repository, root) if step == "repository" else (project.first_commit, root, leave_out_large, with_secrets)
            said = await asyncio.to_thread(*work)
        if said and await self._first_start(root, said):
            return
        await self._open(root, ())

    async def connect(self) -> dict[str, Any]:
        """Connect the CLIs later, after a no at the first start."""
        s = self._project()
        if "--demo" in s.extra:
            raise Refused("The demo has nothing to connect.")
        told = await asyncio.to_thread(project.connect, s.root, True)
        return {"action": "", "said": [[[line]] for line in told] or [[[f"None of {ALL} was found on this computer."]]]}
