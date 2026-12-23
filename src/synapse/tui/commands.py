"""Everything that can be typed into Synapse. Shows things from the state, sends everything else to the kernel."""

from __future__ import annotations

import re
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

from rich.text import Text

from synapse.core import effort, workflow
from synapse.core.kernel import Refused
from synapse.core.log import Event
from synapse.core.settings import SETTINGS
from synapse.core.state import ASSIGNED, OVER, PRIORITIES, Agent, Ask, State, Task
from synapse.tui import views

Send = Callable[..., Awaitable[dict[str, Any]]]


@dataclass
class Reply:
    text: Text | str = ""
    title: str = ""  # with a title it opens as a panel
    live: Callable[[], Text] | None = None  # redraws the panel when something changes
    confirm: Callable[[], Awaitable[Reply]] | None = None  # runs after you type y
    action: str = ""  # quit, clear or shutdown


@dataclass(frozen=True)
class Command:
    name: str
    usage: str
    group: str
    help: str


COMMANDS = {
    c.name: c
    for c in (
        Command("goal", "[text]", "Give work", "Sets the goal everyone works towards. On its own, shows it. /goal clear removes it."),
        Command("brief", "[agent|all]", "See", "What everyone is doing right now. With an agent, its full view."),
        Command("tasks", "[task|ask]", "See", "Every prompt with its steps and tasks, or everything about one of them."),
        Command("files", "", "See", "Which agent holds which files, and who is waiting."),
        Command("report", "", "See", "The shared report. It updates itself."),
        Command("history", "[task|agent|date]", "See", "Everything that happened."),
        Command("add", "cli [model] [effort] [count]", "Control agents", "Opens new agents, for example /add claude opus high 2."),
        Command("show", "agent", "Control agents", "Brings an agent's terminal to the front."),
        Command("effort", "agent|all level", "Control agents", "How hard an agent's model thinks, from its next task. /effort 4821 default undoes it."),
        Command("pause", "agent|all", "Control agents", "Finishes the current task, then takes no new one."),
        Command("stop", "agent|all", "Control agents", "Stops the work, saves it and holds the task."),
        Command("resume", "agent|all", "Control agents", "Continues after /pause, /stop or a restart."),
        Command("restart", "agent", "Control agents", "Gives an agent an empty conversation. It keeps its code and task."),
        Command("role", "agent text", "Control agents", "What an agent is responsible for. This guides who gets which task."),
        Command("remove", "agent", "Control agents", "Disconnects an agent. Its task goes back in the queue."),
        Command("issue", "number", "Manage tasks", "Creates a task from a GitHub issue."),
        Command("assign", "task agent", "Manage tasks", "Moves a task to an agent."),
        Command("priority", "task low|normal|high|urgent", "Manage tasks", "How soon a task is picked up."),
        Command("deps", "[task task]", "Manage tasks", "/deps T8 T7 makes T8 wait for T7. On its own, shows what waits for what."),
        Command("retry", "task [text]", "Manage tasks", "Sends a task back to its agent with your comments."),
        Command("check", "task", "Manage tasks", "Tests finished work again, and has it verified if that was left out."),
        Command("pr", "[task]", "Manage tasks", "Finished work that is ready for you to merge."),
        Command("cancel", "task|ask|job", "Manage tasks", "Drops a task, or everything of a prompt. Its work is kept. With a job, leaves out that step."),
        Command("note", "text", "Records", "Something every agent should know."),
        Command("decision", "text", "Records", "A decision and its reason."),
        Command("save", "", "Records", "Brings the records in the repository up to date now."),
        Command("approvals", "", "Approvals", "Everything that waits for your decision or answer."),
        Command("answer", "number text", "Approvals", "Answers an agent's question."),
        Command("approve", "number", "Approvals", "Allows it. For a task on hold: tries it again. For work with open problems: takes it as it is."),
        Command("deny", "number [reason]", "Approvals", "Refuses it. For a task on hold: drops it. For work with open problems: sends it back."),
        Command("help", "[command]", "General", "This list, or one command."),
        Command("config", "[name] [value]", "General", "Shows or changes settings."),
        Command("env", "[name] [real|test|nothing]", "General", "The variables in your .env files, and what agents get of each. Never shows a value."),
        Command("clear", "", "General", "Clears the activity list. Nothing is deleted."),
        Command("quit", "", "General", "Closes the window. Agents keep working."),
        Command("shutdown", "", "General", "Stops all agents and Synapse."),
    )
}
ALIASES = {"breif": "brief", "exit": "quit"}


class Console:
    def __init__(self, state: State, events: Sequence[Event], send: Send) -> None:
        self.state, self.events, self.send = state, events, send

    async def run(self, line: str) -> Reply:
        """Handle one line. Every problem comes back as text, never as a crash."""
        line = line.strip()
        try:
            if not line:
                return Reply()
            if line.startswith("/"):
                name, _, rest = line[1:].partition(" ")
                name = ALIASES.get(name.lower(), name.lower())
                if name not in COMMANDS:
                    close = [c for c in COMMANDS if c.startswith(name[:3])]
                    return Reply(f"There is no command /{name}." + (f" Did you mean /{close[0]}?" if close else " See /help."))
                return await getattr(self, "_" + name)(rest.strip())
            if line.startswith("@"):
                who, _, text = line[1:].partition(" ")
                if who.lower() == "all":
                    await self.send("ask_all", text=text)
                    return Reply()
                await self.send("add", text=text, agent=self.agent(who).code)
                return Reply()
            await self.send("add", text=line)
            return Reply()
        except Refused as problem:
            return Reply(Text(str(problem), style=views.STATE_COLOURS["waiting"]))

    # ---- finding things ------------------------------------------------------------

    def agent(self, name: str) -> Agent:
        name = name.lstrip("@")
        for a in self.state.present():
            if a.code == name or a.code.rsplit("-", 1)[1] == name:
                return a
        raise Refused(f"There is no agent {name}. See /brief.")

    def task(self, name: str) -> Task:
        name = name.upper()
        found = self.state.tasks.get(name if name.startswith("J") else "T" + name.lstrip("T"))
        if not found:
            raise Refused(f"There is no task {name}. See /tasks.")
        return found

    def ask(self, name: str) -> Ask | None:
        name = name.upper()
        if re.fullmatch(r"A\d+", name) and name not in self.state.asks:
            raise Refused(f"There is no {name}. See /tasks.")
        return self.state.asks.get(name)

    @staticmethod
    def _need(rest: str, count: int, name: str) -> list[str]:
        parts = rest.split(None, count - 1) if rest else []
        if len(parts) < count:
            c = COMMANDS[name]
            raise Refused(f"Usage: /{c.name} {c.usage}")
        return parts

    @staticmethod
    def _number(text: str) -> int:
        if not text.isdigit():
            raise Refused(f"{text} is not a number. See /approvals.")
        return int(text)

    def _panel(self, title: str, draw: Callable[[], Text]) -> Reply:
        return Reply(draw(), title, draw)

    # ---- see -------------------------------------------------------------------------

    async def _brief(self, rest: str) -> Reply:
        if rest and rest != "all":
            code = self.agent(rest).code
            return self._panel(code, lambda: views.agent_view(self.state, self.state.agents[code], time.time()))
        return self._panel("Agents", lambda: views.brief(self.state, time.time()))

    async def _tasks(self, rest: str) -> Reply:
        if a := self.ask(rest):
            return self._panel(a.id, lambda: views.ask_view(self.state, self.state.asks[a.id]))
        if rest:
            task_id = self.task(rest).id
            return self._panel(task_id, lambda: views.task_view(self.state, self.state.tasks[task_id], time.time()))
        return self._panel("Tasks", lambda: views.tasks(self.state))

    async def _files(self, rest: str) -> Reply:
        return self._panel("Files", lambda: views.files(self.state))

    async def _report(self, rest: str) -> Reply:
        return self._panel("Report", lambda: views.report(self.state, time.time()))

    async def _history(self, rest: str) -> Reply:
        what = rest
        if rest and not re.fullmatch(r"\d{4}-\d\d-\d\d", rest):
            a = self.ask(rest)
            what = a.id if a else self.task(rest).id if re.fullmatch(r"[TtJj]\d+", rest) else self.agent(rest).code
        replay, lines = State(), []
        for event in list(self.events):
            replay.apply(event)
            if (not what or views.mentions(event, replay, what)) and (line := views.describe(event, replay)):
                lines.append(Text.assemble((time.strftime("%m-%d %H:%M  ", time.localtime(event.ts)), views.DIM), line))
        return Reply(Text("\n").join(lines[-400:]) if lines else Text("Nothing yet.", style=views.DIM), f"History {what}".strip())

    async def _approvals(self, rest: str) -> Reply:
        return self._panel("Waiting for you", lambda: views.approvals(self.state))

    async def _help(self, rest: str) -> Reply:
        if rest:
            c = COMMANDS.get(ALIASES.get(rest.lstrip("/"), rest.lstrip("/")))
            if not c:
                raise Refused(f"There is no command {rest}.")
            return Reply(Text.assemble((f"/{c.name} {c.usage}".rstrip(), "bold"), f"  {c.help}"))
        out = Text()
        rows = [
            ("any text", "An agent makes one or more tasks of it, for the best agents."), ("@agent text", "Creates one task for that agent."),
            ("a question", "One agent answers it, or the one you name. Nobody edits files."), ("@all question", "Asks everyone. Nobody edits files."),
        ]  # fmt: skip
        for group in dict.fromkeys(c.group for c in COMMANDS.values()):
            out.append(("\n" if out else "") + group + "\n", "bold")
            for left, right in rows if group == "Give work" else ():
                out.append(f"  {left:<34}{right}\n")
            for c in COMMANDS.values():
                if c.group == group:
                    out.append(f"  {f'/{c.name} {c.usage}':<34}{c.help}\n")
        out.append("\nKeys\n", "bold")
        out.append("  Enter sends, Ctrl+J new line, Tab completes, Up and Down earlier prompts, Esc closes a panel")
        return Reply(out, "Help")

    # ---- change -----------------------------------------------------------------------

    async def _goal(self, rest: str) -> Reply:
        if not rest:
            return Reply(Text.assemble(("Goal: ", "bold"), views.clean(self.state.goal) or "none yet"))
        await self.send("goal", text="" if rest.lower() == "clear" else rest)
        return Reply()

    async def _add(self, rest: str) -> Reply:
        cli, *more = self._need(rest, 1, "add")[0].split()
        count = int(more.pop()) if more and more[-1].isdigit() else 1
        level = {"effort": more.pop().lower()} if more and more[-1].lower() in (*effort.LEVELS, effort.DEFAULT) else {}
        await self.send("open", cli=cli, model=" ".join(more), count=count, **level)
        where = "" if self.state.agents and next(iter(self.state.agents.values())).simulated else " Its window may ask you something the first time."
        return Reply(Text(f"Opening {count} {'agent' if count == 1 else 'agents'}…{where}", style=views.DIM))

    async def _several(self, op: str, rest: str) -> Reply:
        names = rest.replace(",", " ").split()
        if not names:
            raise Refused(f"Which agent? Use /{op} with a code such as 4821, or all.")
        done = await self.send(op, agents=names)
        if not done["agents"]:
            return Reply(Text(f"Nothing to {op}.", style=views.DIM))
        said = []
        if asleep := done.get("asleep"):
            said.append(f"Type anything in the window of {', '.join(asleep)} so that it listens again.")
        for code in done.get("yours") or []:
            a = self.state.agents[code]
            said.append(f"You opened {code} yourself, so open it again yourself: {views.reopen(a)}  and then type: synapse join {code}")
        return Reply("\n".join(said))

    async def _pause(self, rest: str) -> Reply:
        return await self._several("pause", rest)

    async def _stop(self, rest: str) -> Reply:
        return await self._several("stop", rest)

    async def _resume(self, rest: str) -> Reply:
        return await self._several("resume", rest)

    async def _show(self, rest: str) -> Reply:
        await self.send("show", agent=self.agent(self._need(rest, 1, "show")[0]).code)
        return Reply()

    async def _restart(self, rest: str) -> Reply:
        a = self.agent(self._need(rest, 1, "restart")[0])
        await self.send("restart", agent=a.code)
        return Reply(Text(f"{a.code} starts again with an empty conversation.", style=views.DIM))

    async def _effort(self, rest: str) -> Reply:
        self._need(rest, 2, "effort")
        *names, level = rest.replace(",", " ").split()
        done = await self.send("effort", agents=names, level=level)
        said, word = [], "its default" if level.lower() == effort.DEFAULT else level.lower()
        later = done["later"]
        now = [code for code in done["agents"] if code not in later]
        if later:
            said.append(f"{', '.join(later)}: {word} from the next task.")
        if now:
            said.append(f"{', '.join(now)}: {word}.")
        for code in done["yours"]:
            said.append(f"You opened {code} yourself, so set it there. Type in its window: {views.set_effort(self.state.agents[code], level)}")
        if done["without"]:
            said.append(f"Not possible for {', '.join(done['without'])}, because its model has no such level.")
        return Reply("\n".join(said))

    async def _issue(self, rest: str) -> Reply:
        done = await self.send("issue", number=self._number(self._need(rest, 1, "issue")[0].lstrip("#")))
        return Reply(f"{done.get('task') or done['ask']} waits for your yes, because a stranger wrote that issue. See /approvals." if done.get("held") else "")

    async def _check(self, rest: str) -> Reply:
        t = self.task(self._need(rest, 1, "check")[0])
        await self.send("check", task=t.id)
        return Reply(Text(f"{t.id} is checked again.", style=views.DIM))

    async def _pr(self, rest: str) -> Reply:
        if rest:
            return await self._tasks(rest)
        return self._panel("Ready to merge", lambda: views.pull_requests(self.state))

    async def _save(self, rest: str) -> Reply:
        done = await self.send("save")
        return Reply(done.get("text", ""))

    async def _role(self, rest: str) -> Reply:
        who, text = self._need(rest, 2, "role")
        await self.send("role", agent=who, text=text)
        return Reply()

    async def _remove(self, rest: str) -> Reply:
        a = self.agent(self._need(rest, 1, "remove")[0])

        async def go() -> Reply:
            await self.send("remove", agent=a.code)
            return Reply()

        return Reply(f"{a.code} is working on {a.task}. Remove it? (y/n)", confirm=go) if a.task else await go()

    async def _assign(self, rest: str) -> Reply:
        task, who = self._need(rest, 2, "assign")
        await self.send("assign", task=task, agent=who)
        return Reply()

    async def _priority(self, rest: str) -> Reply:
        task, level = self._need(rest, 2, "priority")
        await self.send("priority", task=task, priority=level.lower())
        return Reply(f"{task.upper() if self.ask(task) else self.task(task).id} is now {level.lower()}.")

    async def _deps(self, rest: str) -> Reply:
        if rest:
            task, on = self._need(rest, 2, "deps")
            await self.send("deps", task=task, on=on)
            return Reply(f"{self.task(task).id} waits for {self.task(on).id}.")

        def draw() -> Text:
            rows = [(t.id, self.state.waiting_for(t)) for t in self.state.tasks.values() if t.status not in OVER]
            return Text("\n".join(f"{t} waits for {', '.join(d)}" for t, d in rows if d) or "No task waits for another.")

        return self._panel("What waits for what", draw)

    async def _retry(self, rest: str) -> Reply:
        task, _, text = self._need(rest, 1, "retry")[0].partition(" ")
        await self.send("retry", task=task, text=text)
        return Reply()

    async def _cancel(self, rest: str) -> Reply:
        name = self._need(rest, 1, "cancel")[0]
        a = self.ask(name)
        t = None if a else self.task(name)

        async def go() -> Reply:
            await self.send("cancel", task=a.id if a else t.id)
            return Reply()

        if a:
            busy = [o.id for o in workflow.tasks(self.state, a) if o.status not in OVER]
            return Reply(f"This drops {', '.join(busy)}. Cancel {a.id}? (y/n)", confirm=go) if busy else await go()
        if t.job:
            return await go()
        return Reply(f"{t.agent} is working on {t.id}. Cancel it? (y/n)", confirm=go) if t.status in ASSIGNED else await go()

    async def _note(self, rest: str) -> Reply:
        await self.send("note", kind="note", text=rest)
        return Reply()

    async def _decision(self, rest: str) -> Reply:
        await self.send("note", kind="decision", text=rest)
        return Reply()

    async def _answer(self, rest: str) -> Reply:
        number, text = self._need(rest, 2, "answer")
        await self.send("answer", number=self._number(number), text=text)
        return Reply()

    async def _approve(self, rest: str) -> Reply:
        await self.send("approve", number=self._number(self._need(rest, 1, "approve")[0]))
        return Reply()

    async def _deny(self, rest: str) -> Reply:
        number, _, reason = self._need(rest, 1, "deny")[0].partition(" ")
        await self.send("deny", number=self._number(number), reason=reason)
        return Reply()

    async def _config(self, rest: str) -> Reply:
        name, _, value = rest.partition(" ")
        if name and name not in SETTINGS:
            raise Refused(f"There is no setting called {name}. See /config.")
        if value:
            await self.send("config", name=name, value=value.strip())
            return Reply()
        out = Text()
        for key, (default, meaning) in SETTINGS.items():
            if name in ("", key):
                out.append(f"{key:<12}", "bold")
                out.append(f"{views.one_line(self.state.settings.get(key, default)) or 'not set':<24}")
                out.append(meaning + "\n", views.DIM)
        out.rstrip()
        return Reply(out, "" if name else "Settings")

    async def _env(self, rest: str) -> Reply:
        name, _, how = rest.partition(" ")
        if how:
            return Reply((await self.send("env_give", name=name, how=how.strip().lower()))["text"])
        found = (await self.send("env"))["files"]
        if name:
            file, _, only = name.rpartition(":")
            found = [{**f, "missing": [], "variables": [v for v in f["variables"] if v["name"] == only]} for f in found if not file or f["file"] == file]
            if not any(f["variables"] for f in found):
                raise Refused(f"There is no variable {name}. See /env.")
            return Reply(views.environment([f for f in found if f["variables"]]))
        return Reply(views.environment(found), "Environment")

    async def _clear(self, rest: str) -> Reply:
        return Reply(action="clear")

    async def _quit(self, rest: str) -> Reply:
        return Reply(action="quit")

    async def _shutdown(self, rest: str) -> Reply:
        async def go() -> Reply:
            await self.send("shut_down")
            return Reply(action="shutdown")

        busy = sum(1 for a in self.state.present() if a.task)
        what = f"{busy} {'agent is' if busy == 1 else 'agents are'} working. " if busy else ""
        return Reply(f"{what}Stop everyone and shut down? Their work is saved. (y/n)", confirm=go)

    # ---- completion --------------------------------------------------------------------

    def suggestions(self, line: str) -> list[tuple[str, str]]:
        """(the whole line after completing, a short explanation)"""
        if "\n" in line:
            return []
        if line.startswith("/") and " " not in line:
            return [(f"/{c.name} ", f"{c.usage}  {c.help}".strip()) for c in COMMANDS.values() if c.name.startswith(line[1:].lower())]
        if line.startswith("@") and " " not in line:
            people = [("all", "ask everyone a question")] + [(a.code, self.state.status_of(a)) for a in self.state.present()]
            return [(f"@{code} ", note) for code, note in people if line[1:].lower() in code]
        if not line.startswith("/"):
            return []
        head, _, last = line.rpartition(" ")
        name, args = ALIASES.get(line[1:].split(" ")[0], line[1:].split(" ")[0]), len(line.split(" ")) - 2
        kinds = re.split(r"\s+", COMMANDS[name].usage.replace("[", "").replace("]", "")) if name in COMMANDS else []
        kind = kinds[args] if args < len(kinds) else ("agent" if name in ("pause", "stop", "resume") else "")
        found: list[tuple[str, str]] = []
        if "agent" in kind:
            found += [(a.code, self.state.status_of(a)) for a in self.state.present()] + ([("all", "everyone")] if "all" in kind else [])
        if "task" in kind:
            jobs = "job" in kind or name == "assign"
            found += [(t.id, f"{t.status}  {views.one_line(t.text, 50)}") for t in reversed(self.state.tasks.values()) if t.status not in OVER and (jobs or not t.job)]
        if "ask" in kind.split("|") or name == "priority" and args == 0:
            found += [(a.id, views.one_line(a.text, 50)) for a in reversed(self.state.asks.values()) if not workflow.over(self.state, a)]
        if "low" in kind:
            found += [(p, "") for p in PRIORITIES]
        if name == "env":
            wanted = [x.data["variable"] for x in self.state.approvals.values() if "variable" in x.data]
            found += [(v, "an agent asked for it") for v in wanted] if args == 0 else [(how, text) for how, (text, _) in views.GIVES.items()] if args == 1 else []
        if name == "effort" and args:
            a = next((a for a in self.state.present() if line.split()[1] in (a.code, a.code[-4:])), None)
            found += [(level, "") for level in [*(a.levels if a else effort.LEVELS), effort.DEFAULT]]
        if kind == "cli":
            found += [(c, "") for c in views.CLI_COLOURS]
        if name == "config" and args == 0:
            found += [(s, meaning) for s, (_, meaning) in SETTINGS.items()]
        return [(f"{head} {value} ", note) for value, note in found if last.lower() in value.lower()]
