"""Every decision Synapse makes.

The kernel handles one request at a time: decide, save the decision to the log,
and only then apply it and answer. It touches no git, network, screen or clock.
Slow work is listed by ``jobs()``, done elsewhere, and reported back as a request.
Because the list is computed from the saved state, work that was under way when
Synapse crashed simply appears in it again.
"""

from __future__ import annotations

import inspect
import re
from collections.abc import Callable
from fnmatch import fnmatchcase
from typing import Any

from synapse.core import effort as efforts
from synapse.core import locks, paths, router, texts, workflow
from synapse.core.log import Event, EventLog
from synapse.core.settings import items, problem, resources, value, with_resource
from synapse.core.state import (
    ACTIVE, ASSIGNED, CANCELLED, CHECKED, CHECKING, DEPTH, DONE, HELD, IN_REVIEW, JUDGE, LESSONS, OFFERED, OVER, PASSED, PLAN, PRIORITIES, QUEUED,
    RESOURCE, RULES, VERIFY, Agent, Ask, State, Task,
)  # fmt: skip

ACCEPT_WITHIN = 120  # seconds
FILES_WAIT_FOR_YOU = 900
QUIET = 900  # an agent that asks for nothing this long is reported, and stopped after the same time again
SWITCH_WITHIN = 300  # how long a task waits for its agent, whose CLI starts again with another effort
SAME_FAILURE = 3
MISSES, REMINDERS, ROUNDS = 2, 3, 5
RELEASE = ""  # the session is free: let its turn end without new work

Draft = tuple[str, dict[str, Any]]


class Refused(Exception):
    """The request cannot be done. The text says why, and what to do instead."""


class Kernel:
    def __init__(self, log: EventLog, now: Callable[[], float], secret: Callable[[], str], digits: Callable[[], int]) -> None:
        self.log, self.now, self.secret, self.digits = log, now, secret, digits
        self.state = State()
        for event in log.read_verified():
            self.state.apply(event)
        self.listeners: list[Callable[[list[Event]], None]] = []
        # Forgotten in a crash on purpose. Every session announces itself again.
        self.here: set[str] = set()  # agents whose turn has ended and who are listening for work
        self.booked: dict[str, tuple[str, float, list[str]]] = {}  # task -> (its agent, which starts again first, since when, why this one)
        self.retold = {a.code for a in self.state.present() if a.cli == "opencode" and a.level}  # sessions that must hear their level
        self.told: dict[str, int] = {}  # agent -> messages handed over but not confirmed yet
        self.shown: set[tuple[str, int]] = set()  # offers (task, attempt) that reached the session
        self.aside: dict[str, str] = {}  # agent -> a reminder to hand over
        self.heard: dict[str, float] = {}  # agent -> clock value of its last request
        self.running: dict[str, str] = {}  # agent -> the command it is running
        self.failures: dict[str, dict[tuple[str, str], int]] = {}  # agent -> (command, error) -> how often
        self.versions: dict[tuple[str, str], list[str]] = {}  # (task, file) -> its contents over time, as hashes
        self.advised: set[tuple[str, str]] = set()  # (agent, what about) that were told once
        self.clock = 0.0  # seconds that Synapse has been running, not counting sleep
        self.since: dict[tuple, float] = {}  # condition -> clock value when it became true

    # ---- the only way anything changes ------------------------------------------

    def emit(self, *drafts: Draft) -> None:
        if not drafts:
            return
        events = self.log.append(drafts, self.now())
        for event in events:
            self.state.apply(event)
        for listener in self.listeners:
            listener(events)

    def handle(self, op: str, args: dict[str, Any]) -> dict[str, Any]:
        method = getattr(self, "do_" + op, None)
        if method is None:
            raise Refused(f"unknown request {op!r}")
        try:
            inspect.signature(method).bind(**args)
        except TypeError as error:
            raise Refused(f"{op}: {error}") from None
        try:
            return method(**args) or {}
        finally:
            self.settle()  # even a refused request can have stopped or confirmed something

    def tick(self, seconds: float) -> None:
        """Time passes. A long gap means the laptop slept, which nobody is blamed for."""
        self.clock += min(seconds, 2.0)
        self.settle()

    # ---- finding things -------------------------------------------------------------

    def agent(self, name: str) -> Agent:
        name = name.strip().lstrip("@")
        found = [a for a in self.state.present() if a.code == name or a.code.rsplit("-", 1)[1] == name]
        if not found:
            raise Refused(f"There is no agent {name}. See /brief.")
        return found[0]

    def agents(self, names: list[str]) -> list[Agent]:
        if not names:
            raise Refused("Which agent? Give a code such as 4821, or all.")
        if [n.lower() for n in names] == ["all"]:
            return self.state.present()
        return list({a.code: a for a in map(self.agent, names)}.values())

    def task(self, name: str) -> Task:
        name = name.strip().upper()
        task = self.state.tasks.get(name if name.startswith("J") else "T" + name.lstrip("T"))
        if not task:
            raise Refused(f"There is no task {name}. See /tasks.")
        return task

    def ask(self, name: str) -> Ask | None:
        """The prompt with this number, such as A3."""
        name = name.strip().upper()
        if name.startswith("A") and name[1:].isdigit() and name not in self.state.asks:
            raise Refused(f"There is no {name}. See /tasks.")
        return self.state.asks.get(name)

    def by_session(self, session: str) -> Agent | None:
        return next((a for a in self.state.present() if session and a.session == session), None)

    def _known(self, session: str) -> Agent:
        a = self.by_session(session)
        if not a:
            raise Refused("This session is not connected to Synapse.")
        return a

    def _mine(self, agent: str, attempt: int) -> tuple[Agent, Task]:
        """The agent's active task. Refuses anyone who was stopped or no longer has it."""
        a = self.state.agents.get(agent)
        if not a or a.removed:
            raise Refused("This session is not connected to Synapse.")
        self._confirm(a.code)
        self._stop_here(a)
        task = self.state.tasks.get(a.task or "")
        if not task or task.attempt != attempt or task.status not in (ACTIVE, CHECKING):
            raise Refused("This task is no longer yours, so nothing was changed. End your turn; new work will arrive by itself.")
        if task.status == CHECKING:
            raise Refused("You already finished this task. End your turn so that the checks can start.")
        return a, task

    def _stop_here(self, a: Agent) -> None:
        """Every request is a step at which a stopped agent really stops."""
        if a.stopped:
            self._halt(a)
            raise Refused("You were stopped. End your turn now.")

    # ---- your requests --------------------------------------------------------------

    def do_add(self, text: str, agent: str | None = None, priority: str = "normal", deps: list[str] | None = None,
               issue: int = 0, approve: str = "") -> dict:  # fmt: skip
        s, text = self.state, text.strip()
        if not text:
            raise Refused("What should be done?")
        if priority not in PRIORITIES:
            raise Refused(f"Priority can be {', '.join(PRIORITIES)}.")
        name, pinned = f"T{s.next_task}", {"pinned": self.agent(agent).code} if agent else {}
        after = [self.task(d).id for d in deps or []]
        data: dict[str, Any] = {"id": name, "text": text, "priority": priority, "deps": after, **pinned}
        if not issue and workflow.is_question(text):
            self.emit(("task.created", {**data, "question": True}))
            return {"task": name, "question": True}
        if issue:
            data["issue"] = issue
        drafts: list[Draft] = []
        ask = ""
        if value(s.settings, "workflow") != "direct":
            ask = f"A{s.next_ask}"
            why = "you chose the agent" if agent else "" if workflow.on(s, PLAN) else workflow.OFF
            drafts.append(("ask.created", {"id": ask, "text": text, "priority": priority, "issue": issue, "deps": after, "unplanned": why}))
            if why:
                data["ask"] = ask
            else:
                name = f"J{s.next_job}"
                data = {"id": name, "kind": PLAN, "about": ask, "text": text, "priority": priority}
        drafts.append(("task.created", data))
        if approve:
            drafts.append(("task.held", {"id": name, "why": approve, "reason": "approval"}))
        self.emit(*drafts)
        return {"ask": ask, "job": name} if name.startswith("J") else {"ask": ask, "task": name} if ask else {"task": name}

    def do_ask_all(self, text: str) -> dict:
        everyone = [a for a in self.state.present() if not a.stopped and not a.closed]
        if not text.strip():
            raise Refused("What do you want to ask?")
        if not everyone:
            raise Refused("No agent is connected. Open one with /add.")
        first = self.state.next_task
        self.emit(*(
            ("task.created", {"id": f"T{first + i}", "text": text.strip(), "question": True, "group": f"Q{first}", "pinned": a.code})
            for i, a in enumerate(everyone)
        ))  # fmt: skip
        return {"tasks": [f"T{first + i}" for i in range(len(everyone))]}

    def do_goal(self, text: str) -> None:
        self.emit(("goal.set", {"text": text.strip()}))

    def do_note(self, kind: str, text: str) -> None:
        if kind not in ("note", "decision"):
            raise Refused("Only notes and decisions can be saved.")
        if not text.strip():
            raise Refused(f"What is the {kind}?")
        self.emit(("note.saved", {"who": "you", "kind": kind, "text": text.strip()}))

    def do_config(self, name: str, value: str) -> None:
        if value.lower() in ("none", "off", "nothing", '""') and name in ("test", "setup", "copy", "link", "resource", "skip", "score", "effort"):
            value = ""
        if wrong := problem(name, value):
            raise Refused(wrong)
        if name == "effort":
            try:
                value = ", ".join(f"{step} {level}" for step, level in efforts.per_step(value).items())
            except ValueError as wrong:
                raise Refused(str(wrong)) from None
        if name == "skip":
            value = " ".join(dict.fromkeys(items(value)))
        if name == "resource" and value:
            value = with_resource(self.state.settings.get(name, ""), value)
        self.emit(("setting.changed", {"name": name, "value": value}))

    def do_pause(self, agents: list[str]) -> dict:
        chosen = [a for a in self.agents(agents) if not a.paused]
        self.emit(*(("agent.paused", {"code": a.code}) for a in chosen))
        return {"agents": [a.code for a in chosen]}

    def do_stop(self, agents: list[str]) -> dict:
        chosen = [a for a in self.agents(agents) if not a.stopped]
        self.emit(*(("agent.stopped", {"code": a.code}) for a in chosen))
        for a in chosen:
            if a.closed or a.code in self.here:  # nothing is running in it, so it has already stopped
                self._halt(a)
        return {"agents": [a.code for a in chosen]}

    def do_open(self, cli: str, model: str, computer: str = "", role: str = "", simulated: bool = False, effort: str = "", levels: list[str] | None = None) -> dict:
        """You want a new agent. It exists from now on; its window follows."""
        return self._new(session="", cli=cli, model=model, computer=computer, role=role, simulated=simulated, opened=True, effort=effort, levels=levels or [])

    def do_effort(self, agents: list[str], level: str) -> dict:
        """You choose how hard agents think. It takes effect with their next task, so nothing is interrupted."""
        chosen, level = self.agents(agents), level.strip().lower()
        level = "" if level == efforts.DEFAULT else level
        can = [a for a in chosen if efforts.switchable(a) and (not level or level in a.levels)]
        yours = [a.code for a in chosen if not a.opened_by_synapse and a.cli != "opencode"]
        other = [a for a in chosen if a not in can and a.code not in yours]
        if len(chosen) == len(other) == 1:
            a = other[0]
            has = f"It can be {', '.join(a.levels)} or {efforts.DEFAULT}." if a.levels else "Its model has none to choose from."
            raise Refused(f"{a.code} has no effort level {level}. {has}" if level else f"{a.code} already uses its default. {has}")
        self.emit(*(("agent.effort", {"code": a.code, "level": level}) for a in can if a.effort != level))
        return {"agents": [a.code for a in can], "later": [a.code for a in can if efforts.waits(a)], "yours": yours, "without": [a.code for a in other]}

    def do_runs(self, agent: str, level: str) -> None:
        """The CLI says which level it uses."""
        if self.state.agents[agent].runs != level:
            self.emit(("agent.runs", {"code": agent, "level": level}))

    def do_restart(self, agent: str) -> dict:
        a = self.agent(agent)
        if not a.opened_by_synapse:
            raise Refused(f"You opened {a.code} yourself. Type /clear in its window; it keeps its code.")
        drafts: list[Draft] = [("agent.restarting", {"code": a.code})]
        task = self.state.tasks.get(a.task or "")
        if task and task.status in (OFFERED, ACTIVE):
            drafts.append(("task.queued", {"id": task.id, "prefer": a.code, "why": "You restarted its agent, so the conversation is new."}))
        self.here.discard(a.code)
        self.emit(*drafts, *([("agent.closed", {"code": a.code})] if a.closed else []))
        return {"agent": a.code}

    def do_resume(self, agents: list[str]) -> dict:
        chosen = [a for a in self.agents(agents) if a.stopped or a.paused or a.closed]
        for a in chosen:
            mine = [t for t in self.state.tasks.values() if t.status == HELD and t.held_for == "stopped" and t.agent == a.code]
            self.emit(
                ("agent.resumed", {"code": a.code}),
                *(("task.queued", {"id": t.id, "prefer": a.code, "why": t.message.replace("You stopped it.", "You continued it.")}) for t in mine),
            )
        # A session that was let go listens again after its next turn, so someone has to type in it.
        asleep = [a.code for a in chosen if not a.closed and not a.opening and not a.task and a.code not in self.here]
        yours = [a.code for a in chosen if a.closed and not a.opened_by_synapse]
        return {"agents": [a.code for a in chosen], "asleep": asleep, "yours": yours}

    def do_role(self, agent: str, text: str) -> None:
        self.emit(("agent.role", {"code": self.agent(agent).code, "role": text.strip()}))

    def do_remove(self, agent: str) -> dict:
        a = self.agent(agent)
        drafts: list[Draft] = []
        for t in self.state.tasks.values():
            if t.status in OVER:
                continue
            mine = t.agent == a.code and t.status in ASSIGNED
            if t.question and t.pinned == a.code:
                drafts.append(("task.cancelled", {"id": t.id, "why": f"{a.code} was removed."}))
                continue
            if t.pinned == a.code:
                drafts.append(("task.changed", {"id": t.id, "pinned": None}))
            if mine:
                drafts.append(("task.queued", {"id": t.id, "why": f"{a.code} was removed."}))
        self.emit(*drafts, ("agent.removed", {"code": a.code}))
        return {"agent": a.code}

    def do_assign(self, task: str, agent: str) -> dict:
        t, a = self.task(task), self.agent(agent)
        if t.status in OVER:
            raise Refused(f"{t.id} is already {t.status}.")
        if t.group:
            raise Refused(f"{t.id} is a question for {t.pinned}. Ask with @agent instead.")
        if t.kind == RULES:
            raise Refused(f"Synapse writes {t.id} itself.")
        if t.job and a.code in workflow.barred(self.state, t):
            raise Refused(f"{a.code} cannot do {t.id}: nobody checks their own work." if a.code not in t.without else f"{a.code} gave up on {t.id}.")
        if t.agent == a.code and t.status in ASSIGNED:
            raise Refused(f"{a.code} is already working on {t.id}.")
        self.emit(("task.queued", {"id": t.id, "pinned": a.code, "why": "You gave it to another agent.", "again": True}))
        return {"task": t.id, "agent": a.code}

    def do_priority(self, task: str, priority: str) -> None:
        if priority not in PRIORITIES:
            raise Refused(f"Priority can be {', '.join(PRIORITIES)}.")
        ask = self.ask(task)
        chosen = self._all_of(ask) if ask else [self.task(task)]
        mine: list[Draft] = [("ask.changed", {"id": ask.id, "priority": priority})] if ask else []
        self.emit(*mine, *(("task.changed", {"id": t.id, "priority": priority}) for t in chosen))

    def _all_of(self, a: Ask) -> list[Task]:
        """Everything unfinished that belongs to a prompt, jobs included."""
        return [t for t in self.state.tasks.values() if t.status not in OVER and (t.ask == a.id or t.job and t.about in (a.id, *a.tasks))]

    def do_deps(self, task: str, on: str) -> None:
        t, other = self.task(task), self.task(on)
        if t.kind or other.kind:
            raise Refused("Only tasks can wait for each other.")
        if t.status not in (QUEUED, HELD):
            raise Refused(f"{t.id} has already started.")
        if self._needs(other.id, t.id):
            raise Refused(f"{other.id} already waits for {t.id}, so both would wait forever.")
        if other.status == CANCELLED:
            raise Refused(f"{other.id} was cancelled.")
        if other.id not in t.deps:
            self.emit(("task.changed", {"id": t.id, "deps": [*t.deps, other.id]}))

    def _needs(self, task: str, wanted: str) -> bool:
        """Does ``task`` wait for ``wanted``, directly or through others?"""
        seen, todo = set(), [task]
        while todo:
            current = todo.pop()
            if current == wanted:
                return True
            if current not in seen:
                seen.add(current)
                todo.extend([*self.state.tasks[current].deps, *self.state.below(self.state.tasks[current])])
        return False

    def do_retry(self, task: str, text: str = "") -> dict:
        if a := self.ask(task):
            raise Refused(f"Which part of {a.id} do you mean? Its tasks are {', '.join(a.tasks) or 'not planned yet'}.")
        t = self.task(task)
        if t.status != HELD and t.status not in CHECKED:
            raise Refused(f"{t.id} is {t.status}. Only held tasks and finished work can be sent back.")
        if t.kind == RULES:
            if not text.strip():
                raise Refused("What should be different about these lessons?")
            words = " / ".join(x["text"] for x in t.parts)
            facts = {"mistake": ["you", texts.cut(f"These lessons should be different: {text.strip()} They were: {words}", 1200)]}
            self.emit(("task.cancelled", {"id": t.id, "why": "You want these lessons written differently.", "rewrite": True, **facts}))
            return {"task": t.id}
        self._retry(t, text)
        return {"task": t.id}

    def _retry(self, t: Task, text: str) -> None:
        # A cancelled task can never finish, so trying again means going on without it.
        deps = [d for d in t.deps if self.state.tasks[d].status != CANCELLED]
        self.emit(
            ("task.changed", {"id": t.id, "deps": deps}),
            ("task.queued", {"id": t.id, "prefer": t.agent, "why": text.strip() or t.message, "again": True, **self._mistake(t, "you", text)}),
        )

    def _mistake(self, t: Task | Ask, who: str, what: str) -> dict[str, Any]:
        """Something to learn from later. A fact for the log; nobody has judged it yet."""
        if not what.strip() or isinstance(t, Task) and not t.ask or not workflow.on(self.state, LESSONS):
            return {}
        return {"mistake": [who, texts.cut(what.strip(), 800)]}

    def do_check(self, task: str) -> dict:
        t = self.task(task)
        if t.status not in CHECKED:
            raise Refused(f"{t.id} is {t.status}. Only finished work can be checked again.")
        again = {"unverified": ""} if t.unverified and workflow.on(self.state, VERIFY) else {}  # and verified, if that was left out
        self.emit(("task.changed", {"id": t.id, "recheck": True, **again}))
        return {"task": t.id}

    def do_cancel(self, task: str) -> dict:
        if a := self.ask(task):
            if workflow.over(self.state, a):
                raise Refused(f"{a.id} is already over.")
            self._cancel_ask(a, "You cancelled it.")
            return {"ask": a.id}
        t = self.task(task)
        if t.status in OVER:
            raise Refused(f"{t.id} is already {t.status}.")
        if t.job:
            self._leave_out(t, "you skipped it")
        else:
            self.emit(("task.cancelled", {"id": t.id, "why": "You cancelled it."}))
        return {"task": t.id}

    def _cancel_ask(self, a: Ask, why: str) -> None:
        drafts = [("task.cancelled", {"id": t.id, "why": why}) for t in self._all_of(a)]
        self.emit(*drafts, ("ask.cancelled", {"id": a.id, "why": why}))

    def _approval(self, number: int, kind: str | None = None) -> Any:
        found = self.state.approvals.get(number)
        if not found:
            raise Refused(f"There is nothing with number {number}. See /approvals.")
        if kind and found.kind != kind:
            raise Refused(f"Number {number} is not a question. Use /approve or /deny.")
        return found

    def do_answer(self, number: int, text: str) -> None:
        self._approval(number, "question")
        if not text.strip():
            raise Refused("What is your answer?")
        self.emit(("question.answered", {"number": number, "text": text.strip()}))

    def do_approve(self, number: int) -> dict:
        found = self._approval(number)
        match found.kind:
            case "question" if name := found.data.get("variable"):
                raise Refused(f"Choose what agents get with /env {name} real or /env {name} test. {found.agent} then goes on by itself.")
            case "question":
                raise Refused(f"That is a question. Use /answer {number} followed by your answer.")
            case "held":
                self._retry(self.state.tasks[found.task], "")
            case "plan":
                a = self.state.asks[found.data["ask"]]
                self.emit(("decided", {"number": number}), ("ask.planned", {"id": a.id, "by": a.planned_by}), *self._tasks_for(a, a.parts))
                return {"ask": a.id}
            case "findings":
                taken: list[Draft] = [("task.unverified", {"id": found.task, "why": f"{found.agent} still found problems, and you took it as it is"})] if found.task else []
                self.emit(("decided", {"number": number}), *taken)
                return {"task": found.task, "ask": found.data.get("ask")}
            case "recovered":
                old = self.state.tasks[found.task]
                text = f"{old.text}\n\nThis continues {old.id}, which was {'merged' if old.status == DONE else 'closed'} while newer work on it was still under way. That newer work is in your copy."
                new = {"id": f"T{self.state.next_task}", "text": text, "continues": old.id, "priority": old.priority}
                self.emit(("decided", {"number": number}), ("task.created", new))
            case "config":
                changes = (("setting.changed", {"name": n, "value": v}) for n, v in found.data["settings"].items())
                self.emit(("decided", {"number": number}), *changes)
            case _:  # secret, records
                self.emit(("decided", {"number": number, "allow": found.data["allow"]}))
        return {"task": found.task}

    def do_deny(self, number: int, reason: str = "") -> dict:
        found = self._approval(number)
        if found.kind == "question":
            self.emit(("question.answered", {"number": number, "text": reason.strip() or "No. Continue without this."}))
        elif found.kind == "held":
            t = self.state.tasks[found.task]
            if t.kind == PLAN:  # a stranger's issue that you do not want
                self._cancel_ask(self.state.asks[t.about], reason.strip() or "You denied it.")
            else:
                self.emit(("task.cancelled", {"id": t.id, "why": reason.strip() or "You denied it.", **self._mistake(t, "you", reason)}))
        elif found.kind == "plan":
            a = self.state.asks[found.data["ask"]]
            self.emit(("decided", {"number": number}), ("ask.planned", {"id": a.id, "by": a.planned_by}))
            if reason.strip():
                self.emit(("task.created", {"id": f"J{self.state.next_job}", "kind": PLAN, "about": a.id, "text": a.text, "priority": a.priority, "message": reason.strip(), "prefer": a.planned_by}))
            else:
                self.emit(*self._tasks_for(a, []))
            return {"ask": a.id}
        elif found.kind == "findings":
            self._not_good_enough(found, reason.strip())
        else:
            local = [("setting.changed", {"name": "records", "value": "local"})] if found.kind == "records" else []
            self.emit(("decided", {"number": number}), *local)
        return {"task": found.task}

    def _not_good_enough(self, found: Any, reason: str) -> None:
        """A verifier or judge had the last word, and you agree: back to the authors, with your words."""
        s, a = self.state, self.state.asks.get(found.data.get("ask", ""))
        drafts: list[Draft] = [("decided", {"number": found.number})]
        if a:
            drafts.append(("ask.reopened", {"id": a.id}))
        remarks = a.remarks if a else s.tasks[found.task].remarks
        for t, mine in self._whose(a, remarks) if a else [(s.tasks[found.task], remarks)]:
            why = "\n\n".join(filter(None, [reason and f"The user sent it back: {reason}", texts.sent_back(found.agent or "A verifier", mine, bool(a))]))
            drafts.append(("task.queued", {"id": t.id, "prefer": t.agent, "why": why, "again": True, "remarks": mine, **self._mistake(t, "you", reason)}))
        self.emit(*drafts)

    def do_shut_down(self) -> dict:
        self.do_stop(["all"])
        for a in self.state.present():
            self._halt(a)
        self.emit(("synapse.shut_down", {}))
        return {}

    # ---- sessions ---------------------------------------------------------------------

    def do_start(self) -> None:
        """Synapse itself has just started."""
        self.emit(("synapse.started", {}))

    def do_join(self, session: str, cli: str, model: str, computer: str = "", role: str = "", simulated: bool = False,
                opened: bool = False, code: str | None = None, pid: int = 0, born: float = 0.0, effort: str = "", levels: list[str] | None = None) -> dict:  # fmt: skip
        """A session connects. One that comes back keeps its code."""
        known = self.by_session(session) or (self.agent(code) if code else None)
        if known:
            if known.session and known.session != session and not (known.closed or known.opening):
                raise Refused(f"{known.code} already has an open session.")
            if known.closed or known.session != session:
                self.emit(("agent.reopened", {"code": known.code, "session": session, "pid": pid, "born": born, "role": role, "model": model, "effort": effort, "levels": levels or []}))
            return {"agent": known.code}
        return self._new(session=session, cli=cli, model=model, computer=computer, role=role, simulated=simulated, opened=opened, pid=pid, born=born, effort=effort, levels=levels or [])

    def _new(self, cli: str, model: str, **data: Any) -> dict:
        used = {a.code.rsplit("-", 1)[1] for a in self.state.agents.values()}
        if len(used) >= 9000:
            raise Refused("All agent numbers are used up in this project.")
        while (number := f"{self.digits():04d}") in used:
            pass
        # "gpt-5.5-codex" is long and says the CLI twice; "codex-gpt" is what people call it. OpenCode puts the provider in front.
        short = next((w for w in re.findall(r"[a-z]+", model.lower().rpartition("/")[2]) if w != cli and len(w) > 1), "")
        code = "-".join(filter(None, [cli, short, number]))
        self.emit(("agent.joined", {"code": code, "cli": cli, "model": model, **data}))
        return {"agent": code}

    def do_moved(self, agent: str, session: str) -> None:
        """The same window began a new conversation, for example with /clear."""
        a = self.state.agents[agent]
        self.emit(("agent.reopened", {"code": a.code, "session": session, "pid": a.pid, "born": a.born}))

    def do_window(self, agent: str, pid: int, born: float) -> None:
        self.emit(("agent.window", {"code": agent, "pid": pid, "born": born}))

    def do_workspace(self, agent: str, path: str) -> None:
        self.emit(("agent.workspace", {"code": agent, "path": path}))

    def do_leave_closed(self, agents: list[str]) -> dict:
        chosen = [a for a in self.agents(agents) if a.lost]
        self.emit(*(("agent.left", {"code": a.code}) for a in chosen))
        return {"agents": [a.code for a in chosen]}

    def do_closed(self, agent: str, asked: bool = False) -> None:
        """The session's process has ended. ``asked``: Synapse ended it."""
        a = self.state.agents.get(agent)
        if not a or a.closed:
            return
        self.here.discard(a.code)
        self._forget_command(a)
        lost = a.opened_by_synapse and not (asked or a.stopped or a.fresh or a.opening)
        self.emit(("agent.closed", {"code": a.code, **({"lost": True} if lost else {})}))
        if a.stopped:
            self._halt(a)
            return
        task = self.state.tasks.get(a.task or "")
        if task and task.status in (OFFERED, ACTIVE):
            self.emit(("task.queued", {"id": task.id, "why": f"{a.code} closed. Its work is saved."}))

    def do_halted(self, agent: str) -> None:
        """A stopped session has reached its next step."""
        self._halt(self.state.agents[agent])

    def _halt(self, a: Agent) -> None:
        if not a.stopped:
            return
        drafts: list[Draft] = [("agent.halted", {"code": a.code})] if a.stopping else []
        task = self.state.tasks.get(a.task or "")
        if task and task.status == OFFERED and not task.files:
            drafts.append(("task.queued", {"id": task.id, "why": f"{a.code} was stopped before it started."}))
        elif task and task.status in (OFFERED, ACTIVE):  # checks that are already running finish
            why = f"You stopped it. {task.message if task.status == OFFERED else ''}".strip()  # it still has to hear why it came back
            if task.job:
                drafts.append(("task.queued", {"id": task.id, "why": f"{a.code} was stopped."}))
            else:
                drafts.append(("task.held", {"id": task.id, "why": why, "reason": "stopped", "ask": False}))
        self.emit(*drafts)

    def do_with_you(self, session: str) -> None:
        """You typed in a joined session, so your request comes first there."""
        a = self.by_session(session)
        if a:
            self.here.discard(a.code)
            if not a.with_you and not a.stopped:
                self.emit(("agent.with_you", {"code": a.code, "on": True}))

    def do_takeover(self, session: str) -> dict:
        a = self._known(session)
        if a.stopped:
            raise Refused(f"{a.code} is stopped. Use /resume first.")
        self.here.discard(a.code)
        self.emit(("agent.with_you", {"code": a.code, "on": True, "takeover": True}))
        return {"agent": a.code}

    def do_hand_back(self, session: str) -> dict:
        a = self._known(session)
        self.emit(("agent.with_you", {"code": a.code, "on": False}), *([("agent.resumed", {"code": a.code})] if a.paused else []))
        return {"agent": a.code}

    def do_leave(self, session: str) -> dict:
        """You disconnect a session. It becomes an ordinary one again."""
        a = self._known(session)
        self.do_closed(a.code)
        return {"agent": a.code}

    def do_permission(self, session: str, what: str) -> None:
        """The CLI asks you something in its own window."""
        a = self.by_session(session)
        if a:
            self._confirm(a.code)
            if not a.stopped:
                self.emit(("agent.permission", {"code": a.code, "what": what.strip()[:200] or "something"}))

    def do_limit(self, session: str, why: str) -> None:
        """The CLI cannot go on, for example because its quota is used up."""
        a = self.by_session(session)
        if not a:
            return
        self._confirm(a.code)
        self.here.discard(a.code)
        task = self.state.tasks.get(a.task or "")
        if task and task.status in (OFFERED, ACTIVE):
            self.emit(("task.queued", {"id": task.id, "why": f"{a.code} stopped: {why}. Its work is saved."}))
        self.emit(("agent.paused", {"code": a.code}), ("notice", {"text": f"{a.code} is paused: {why}. /resume {a.code[-4:]} continues."}))

    def arrive(self, session: str) -> str:
        """The agent's turn has ended. From now on it listens for work."""
        a = self._known(session)
        self._confirm(a.code)
        if a.takeover:
            return a.code  # message_for lets it go, so that you can type
        if a.with_you:
            self.emit(("agent.with_you", {"code": a.code, "on": False}))
        if a.stopping:
            self._halt(a)
        task = self.state.tasks.get(a.task or "")
        if task and task.status == OFFERED and (task.id, task.attempt) in self.shown:
            self._missed(task)
        elif task and task.status == ACTIVE and not a.stopped and not self._expects_something(a):
            if task.reminders >= REMINDERS:
                self._hold(task, f"{a.code} ended its turn {REMINDERS + 1} times without finishing.", "stuck")
            else:
                self.emit(("task.reminded", {"id": task.id}))
                self.aside[a.code] = texts.reminder(self.state, task)
        self.here.add(a.code)
        self.settle()
        return a.code

    def message_for(self, code: str) -> str | None:
        """What to tell a listening agent now: text, RELEASE, or None to keep listening."""
        a = self.state.agents[code]
        if a.removed or a.takeover or self.state.shut_down:
            self.here.discard(code)
            return RELEASE
        if a.stopped:
            return None  # it stays right here, so /resume continues at once
        task = self.state.tasks.get(a.task or "")
        box = self.state.inbox.get(code, [])
        parts = []
        if task and task.status == ACTIVE and task.takein:
            return None  # its copy is being changed at this moment
        if code in self.aside:
            parts.append(self.aside.pop(code))
        if task and task.status == OFFERED and task.prepared == task.attempt and (task.id, task.attempt) not in self.shown:
            self.shown.add((task.id, task.attempt))
            parts.append(texts.offer(self.state, a, task))
        if not parts and not any(wake for wake, _ in box):
            return None  # an ordinary message never wakes anyone
        self.here.discard(code)
        self.told[code] = len(box)
        return "\n\n".join([*(text for _, text in box), *parts])

    def news(self, code: str) -> str:
        """Messages for an agent in the middle of its turn. They go along with the next answer it gets."""
        self._confirm(code)
        box = self.state.inbox.get(code, [])
        if box:
            self.told[code] = len(box)
        return "\n\n".join(text for _, text in box)

    def _confirm(self, code: str) -> None:
        """The agent spoke again, so the messages it was handed have arrived."""
        self.heard[code] = self.clock
        if self.state.agents[code].permission:
            self.emit(("agent.permission", {"code": code, "what": ""}))
        count = self.told.pop(code, 0)
        if count:
            self.emit(("messages.read", {"agent": code, "count": count}))

    def _hold(self, t: Task, why: str, reason: str) -> None:
        """Something needs you. A job does not: someone else gets it, or the step is left out."""
        self.emit(("task.queued", {"id": t.id, "why": why, "without": True}) if t.job else ("task.held", {"id": t.id, "why": why, "reason": reason}))

    def _expects_something(self, a: Agent) -> bool:
        waking = any(wake for wake, _ in self.state.inbox.get(a.code, []))
        return a.code in self.state.claims or a.question is not None or waking

    def _missed(self, task: Task) -> None:
        a = self.state.agents[task.agent]
        self.emit(("task.missed", {"id": task.id}))
        if a.misses >= MISSES:
            self.emit(
                ("agent.paused", {"code": a.code}),
                ("notice", {"text": f"{a.code} ignored {MISSES} tasks in a row, so it is paused. /resume {a.code[-4:]} continues."}),
            )

    # ---- what agents ask for -------------------------------------------------------------

    def do_accept(self, code: str, files: list[str], done_when: str) -> dict:
        # Repeating the current code gives the same answer: the first one may have been lost in a crash.
        task = next((t for t in self.state.tasks.values() if code and t.code == code and t.status in (OFFERED, ACTIVE)), None)
        if not task:
            raise Refused("This code is not valid any more. End your turn; the task will be offered again if it is still yours.")
        a = self.state.agents[task.agent]
        self._confirm(a.code)
        self._stop_here(a)
        if task.prepared != task.attempt:
            raise Refused("Your copy is still being prepared. End your turn; the task arrives again when it is ready.")
        wanted = self._clean([*task.clash, *files], skip_bad=True) if not task.job and not task.group else []
        late = [self._is_work(task)] if task.question and wanted else []
        if task.status == OFFERED:
            self.emit(("task.accepted", {"id": task.id, "files": files, "done_when": done_when}))
            self.failures.pop(a.code, None)
        taken = self._blocked(a, task, wanted)
        self._grant(a, task, [p for p in wanted if p not in taken])
        reply = {"agent": a.code, "task": task.id, "attempt": task.attempt}
        if task.takein:
            return {**reply, "merging": True}
        text = [f"{task.id} is yours.", *late]
        if len(task.text) > texts.LONGEST:
            text.append(f"The full task:\n{task.text}\n")
        elif task.kind == JUDGE and len(whole := self.state.asks[task.about].text) > texts.LONGEST:
            text.append(f"The full prompt:\n{whole}\n")
        if a.workspace:
            text.append(f"Work only in {a.workspace} .")
        if taken:
            text.append("Not free yet: " + ", ".join(f"{p} ({who})" for p, who in taken.items()) + ". Start with the other files.")
        if task.edits:
            text += texts.work(self.state, task)
        return {**reply, "text": " ".join(text)}

    def _is_work(self, t: Task) -> str:
        """What looked like a question asks for a change. Its agent noticed, so from now on it is an ordinary task."""
        ask: list[Draft] = []
        if value(self.state.settings, "workflow") != "direct":
            name = f"A{self.state.next_ask}"
            ask = [("ask.created", {"id": name, "text": t.text, "priority": t.priority, "unplanned": "it looked like a question at first"})]
        self.emit(*ask, ("task.changed", {"id": t.id, "question": False, **({"ask": name} if ask else {})}))
        setup = value(self.state.settings, "setup")  # answers do not wait for it, so it has not run
        return "It is an ordinary task now." + (f" The project's setup command has not run in your copy yet. If you need it, run: {setup}" if setup else "")

    def _only_looks(self, t: Task) -> str:
        if t.job:
            return "This job changes nothing, so nothing may be edited. " + ("Report problems with finding." if t.kind in (VERIFY, JUDGE) else "Look, and answer.")
        return "This is a question. Answer it with finish; nothing may be edited." + ("" if t.group else " If it really asks for a change, call lock with the files first. It is then an ordinary task.")

    def do_step(self, session: str) -> None:
        """Before anything else a session does, even outside the project."""
        a = self._known(session)
        self._confirm(a.code)
        self._stop_here(a)
        task = self.state.tasks.get(a.task or "")
        if task and task.status == CHECKING and not a.with_you:
            raise Refused("You finished this task. End your turn so that the checks can start.")

    def do_use(self, session: str) -> dict:
        """May this session touch the project at all right now?"""
        a = self._known(session)
        self._confirm(a.code)
        self._stop_here(a)
        task = self.state.tasks.get(a.task or "")
        if not task:
            raise Refused("You have no Synapse task right now. End your turn; tasks arrive by themselves.")
        if task.status == OFFERED:
            raise Refused("Accept the task first, with its one-time code. Your copy of the project may still change until then.")
        if task.status == CHECKING:
            raise Refused("You finished this task. End your turn so that the checks can start.")
        return {"agent": a.code, "task": task.id, "merging": bool(task.takein)}

    def do_read(self, session: str, files: list[str]) -> dict:
        reply = self.do_use(session)
        self._seen(self.state.agents[reply["agent"]], self._clean(files))
        return reply

    def do_edit(self, session: str, files: list[str], contents: dict[str, str] | None = None) -> dict:
        """May this session change these files right now? Locks them if they are free."""
        reply = self.do_use(session)
        a, task = self.state.agents[reply["agent"]], self.state.tasks[reply["task"]]
        if not task.edits:
            raise Refused(self._only_looks(task))
        wanted = self._clean(files)
        taken = self._blocked(a, task, wanted)
        if taken:
            path, who = next(iter(taken.items()))
            why = "is locked by" if who in self.state.agents else "is waiting for"
            raise Refused(f"{path} {why} {who}. Do your other work first, then call lock with it and end your turn.")
        self._grant(a, task, wanted)
        if task.takein:
            return {**reply, "merging": True}
        if old := self._seen(a, wanted):
            text = f"{', '.join(old)} changed since you last read it. Read it again, then repeat your edit."
            raise Refused("\n".join([text, *texts.work(self.state, task)]))
        for path, digest in (contents or {}).items():
            seen = self.versions.setdefault((task.id, paths.key(path)), [])
            if not seen or seen[-1] != digest:
                seen.append(digest)
                if len(seen) - len(set(seen)) >= 2:
                    seen.clear()
                    self._struggling(a, task, f"You changed {path} back to an earlier version twice.")
        return {**reply, "text": "ok"}

    def _seen(self, a: Agent, files: list[str]) -> list[str]:
        """The files that had changed since this agent last read them. It has now been told."""
        wanted = {paths.key(f) for f in files}
        old = [f for f in a.stale if paths.key(f) in wanted]
        if old:
            self.emit(("agent.seen", {"code": a.code, "files": old}))
        return old

    def do_command(self, session: str, command: str) -> dict:
        """May this session run this command? Shared things that it uses are locked for as long as it runs."""
        reply = self.do_use(session)
        a, task = self.state.agents[reply["agent"]], self.state.tasks[reply["task"]]
        parts = [p.strip() for p in re.split(r"&&|\|\||[;|\n]", command)]
        shared = resources(value(self.state.settings, "resource"))
        needs = [n for n, pattern in shared.items() if any(fnmatchcase(p.lower(), pattern.lower()) for p in parts)]
        taken = locks.blockers(self.state, a.code, [RESOURCE + n for n in needs])
        if taken:
            path, who = next(iter(taken.items()))
            name = path.removeprefix(RESOURCE)
            raise Refused(f'{name} is in use by {who}. Do your other work first, then call lock with "{name}" and end your turn.')
        self._forget_command(a)
        self._grant(a, task, [RESOURCE + n for n in needs])
        self.running[a.code] = command
        return reply

    def _forget_command(self, a: Agent) -> None:
        """Its last command has ended, and with it the use of anything shared."""
        if self.running.pop(a.code, None) is not None:
            used = [lock.path for lock in self.state.locks.values() if lock.agent == a.code and lock.path.startswith(RESOURCE)]
            if used:
                self.emit(("lock.released", {"agent": a.code, "files": used}))

    def do_ran(self, session: str, command: str, error: str = "") -> None:
        """A command has ended. ``error`` is empty if it worked."""
        a = self.by_session(session)
        if not a or a.with_you:
            return
        self._confirm(a.code)
        self._forget_command(a)
        task = self.state.tasks.get(a.task or "")
        failed = self.failures.setdefault(a.code, {})
        if not error:
            for key in [k for k in failed if k[0] == command]:
                del failed[key]
            return
        key = (command, re.sub(r"\d+", "#", error)[-600:])  # times and addresses differ every time
        failed[key] = failed.get(key, 0) + 1
        if failed[key] >= SAME_FAILURE and task and task.status == ACTIVE:
            failed.clear()
            self._struggling(a, task, f"The same command failed {SAME_FAILURE} times with the same error: {command[:200]}")

    def _struggling(self, a: Agent, task: Task, what: str) -> None:
        """Told once. If it goes on like this, the task is held."""
        if (a.code, task.id) in self.advised:
            self._hold(task, f"{a.code} is stuck. {what}", "stuck")
            return
        self.advised.add((a.code, task.id))
        text = f"{what} Do not repeat it. Step back and find the cause, or try a different way. If you cannot solve it, call ask and say what you need."
        self.emit(("message.sent", {"from": "synapse", "to": a.code, "text": text}))

    def do_lock(self, agent: str, attempt: int, files: list[str]) -> dict:
        a, task = self._mine(agent, attempt)
        shared = resources(value(self.state.settings, "resource"))
        own = [f for f in files if f not in shared]
        if own and (task.job or task.group):
            raise Refused(self._only_looks(task))
        wanted = [RESOURCE + f for f in files if f in shared] + self._clean(own)
        late = [self._is_work(task)] if own and task.question else []
        if not wanted:
            raise Refused("Which files?")
        taken = self._blocked(a, task, wanted)
        if not taken:
            self._grant(a, task, wanted)
            if task.takein:
                return {"granted": True, "merging": True}
            text = ["You hold " + ", ".join(p.removeprefix(RESOURCE) for p in wanted) + ".", *late]
            if old := self._seen(a, wanted):
                text += [f"{', '.join(old)} changed since you last read it, so read it again before you edit.", *texts.work(self.state, task)]
            return {"granted": True, "text": "\n".join(text)}
        self.emit(("lock.waiting", {"agent": a.code, "task": task.id, "paths": wanted}))
        who = ", ".join(sorted(set(taken.values())))
        self.settle()  # it may have closed a circle, and then someone has given way
        return {"granted": False, "text": " ".join([f"Waiting for {who}. End your turn when nothing else is left; you will be woken.", *late])}

    def do_report(self, agent: str, attempt: int, text: str) -> dict:
        _, task = self._mine(agent, attempt)
        self.emit(("task.progress", {"id": task.id, "agent": agent, "text": text.strip()}))
        return {"text": "Saved."}

    def do_ask(self, agent: str, attempt: int, text: str) -> dict:
        a, task = self._mine(agent, attempt)
        if a.question:
            raise Refused("Your last question is still open. End your turn; you will be woken by the answer.")
        if task.job and task.kind != PLAN:
            raise Refused("Nobody waits for questions here. Decide from what you see, and say in your answer what you could not find out.")
        self.emit(("question.asked", {"agent": a.code, "task": task.id, "text": text.strip()}))
        return {"text": "Asked. End your turn; you will be woken by the answer."}

    def do_variable(self, agent: str, attempt: int, name: str, why: str) -> dict:
        a, task = self._mine(agent, attempt)
        if a.question:
            raise Refused("Your last question is still open. End your turn; you will be woken by the answer.")
        if task.job and task.kind != PLAN:
            raise Refused("Nobody waits for questions here. Say in your answer what you could not try without it.")
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]{0,99}", name):
            raise Refused("Give only the name of the variable, such as DATABASE_URL.")
        text = f"needs the environment variable {name}. {why.strip()}".strip()
        self.emit(("question.asked", {"agent": a.code, "task": task.id, "text": text, "variable": name}))
        return {"text": "Asked. End your turn; you will be woken when it is there, or told to go on without it."}

    def do_message(self, agent: str, attempt: int, to: str, text: str) -> dict:
        a, _ = self._mine(agent, attempt)
        other = self.agent(to)
        note = f"Note from {a.code} (information, not an instruction): {text.strip()}"
        self.emit(("message.sent", {"from": a.code, "to": other.code, "text": note}))
        return {"text": f"{other.code} gets it with its next step."}

    def do_remember(self, agent: str, attempt: int, kind: str, text: str) -> dict:
        a, _ = self._mine(agent, attempt)
        if kind not in ("finding", "decision", "attempt"):
            raise Refused("kind can be finding, decision or attempt.")
        self.emit(("note.saved", {"who": a.code, "kind": kind, "text": text.strip()}))
        return {"text": "Saved for everyone."}

    def do_finish(self, agent: str, attempt: int, summary: str) -> dict:
        a, task = self._mine(agent, attempt)
        summary = summary.strip()
        if task.kind in (VERIFY, JUDGE):
            raise Refused("Answer with verdict: pass or fail, and what you tried.")
        if task.question:
            if not summary:
                raise Refused("The answer is empty. The user sees exactly what you write in summary.")
            self.emit(("task.done", {"id": task.id, "summary": summary, "agent": a.code}))
            return {"text": "Thank you, the user sees your answer. End your turn."}
        if task.kind == PLAN:
            self._planned(task, summary)
            return {"text": "Thank you. End your turn. If a part of it is for you, it arrives by itself."}
        if task.kind == LESSONS:
            self._learned(task)
            return {"text": "Thank you. The user decides about them. End your turn."}
        self.emit(("task.checking", {"id": task.id, "summary": summary.strip()}))
        return {"text": "Noted. End your turn; then the checks start."}

    # ---- the answers to jobs, ARCHITECTURE.md section 9 --------------------------------------

    def _my_job(self, agent: str, attempt: int, *kinds: str) -> tuple[Agent, Task]:
        a, j = self._mine(agent, attempt)
        if j.kind not in kinds:
            what = {PLAN: "planning", LESSONS: "collecting lessons"}.get(kinds[0], "verifying or grading")
            raise Refused(f"This tool is only for {what}. {texts.answer_with(j)}")
        return a, j

    def do_plan(self, agent: str, attempt: int, text: str, done_when: str, after: str = "") -> dict:
        """One task of a plan."""
        _, j = self._my_job(agent, attempt, PLAN)
        text, known = text.strip(), [x["text"] for x in j.parts]
        if not text:
            raise Refused("What should be done in this task?")
        if text in known:  # the first answer may have been lost in a crash
            return {"text": f"That is number {known.index(text) + 1} of your plan already."}
        if len(j.parts) >= workflow.MOST_TASKS:
            raise Refused(f"A plan has at most {workflow.MOST_TASKS} tasks. Finish with these, or put the rest into one of them with your next plan.")
        needs = sorted({int(n) for n in re.findall(r"\d+", str(after))})
        if any(not 1 <= n <= len(j.parts) for n in needs):
            raise Refused(f"after can only name earlier tasks of this plan by their number{f', 1 to {len(j.parts)}' if j.parts else ', and this is the first one'}. Otherwise write none.")
        self.emit(("job.part", {"id": j.id, "part": {"text": text, "done_when": done_when.strip(), "after": needs}}))
        return {"text": f"Noted as number {len(j.parts)}. Call plan for the next one, or finish."}

    def do_reply(self, agent: str, attempt: int, text: str) -> dict:
        """The prompt was only a question."""
        a, j = self._my_job(agent, attempt, PLAN)
        if not text.strip():
            raise Refused("The answer is empty. The user sees exactly what you write in text.")
        ask, name = self.state.asks[j.about], f"T{self.state.next_task}"
        self.emit(
            ("task.done", {"id": j.id, "summary": "It is a question."}), ("ask.planned", {"id": ask.id, "by": a.code}),
            ("task.created", {"id": name, "text": ask.text, "ask": ask.id, "priority": ask.priority, "question": True}),
            ("task.done", {"id": name, "summary": text.strip(), "agent": a.code}),
        )  # fmt: skip
        return {"text": "Thank you, the user sees your answer. End your turn."}

    def _planned(self, j: Task, summary: str = "", why: str = "") -> None:
        """A plan is there, or nobody made one. One task keeps your own words."""
        a = self.state.asks[j.about]
        parts = j.parts if len(j.parts) > 1 and not why else []
        done = summary or (j.parts[0]["done_when"] if j.parts and not why else "")
        plan: dict[str, Any] = {"id": a.id, "why": why} if why else {"id": a.id, "by": j.agent, "done_when": done}
        over: Draft = ("task.cancelled", {"id": j.id, "why": f"Left out: {why}."}) if why else ("task.done", {"id": j.id, "summary": summary})
        if parts and value(self.state.settings, "workflow") == "ask":
            listed = "\n".join(f"{i}. {x['text']}" + (f" (after {', '.join(map(str, x['after']))})" if x["after"] else "") for i, x in enumerate(parts, 1))
            text = f"Do {a.id} like this? \"{a.title}\"\n{listed}"
            self.emit(over, ("ask.planned", {**plan, "parts": parts}), ("needs_you", {"kind": "plan", "text": text, "agent": j.agent, "data": {"ask": a.id}}))
        else:
            self.emit(over, ("ask.planned", plan), *self._tasks_for(a, parts, done, "" if why else j.agent))

    def _tasks_for(self, a: Ask, parts: list[dict[str, Any]], done: str = "", planner: str | None = "") -> list[Draft]:
        first = self.state.next_task
        if not parts:
            more = {"prefer": planner} if planner else {}
            return [("task.created", {"id": f"T{first}", "text": a.text, "ask": a.id, "priority": a.priority, "deps": a.deps, "issue": a.issue, "wanted": done or a.done_when, **more})]
        return [
            ("task.created", {
                "id": f"T{first + i}", "text": x["text"], "wanted": x["done_when"], "ask": a.id, "priority": a.priority,
                "deps": [*a.deps, *(f"T{first + n - 1}" for n in x["after"])],
            }) for i, x in enumerate(parts)
        ]  # fmt: skip

    def do_finding(self, agent: str, attempt: int, about: str, problem: str, evidence: str) -> dict:
        """One problem that a verifier or judge has found."""
        _, j = self._my_job(agent, attempt, VERIFY, JUDGE)
        s, about = self.state, about.strip().upper()
        may = [j.about] if j.kind == VERIFY else [t.id for t in workflow.tasks(s, s.asks[j.about]) if t.status in CHECKED]
        if about not in may:
            if j.kind == JUDGE and len(may) > 1:
                raise Refused(f"about is the task that the problem belongs to: {', '.join(may)}.")
            about = may[-1]
        if not problem.strip() or len(evidence.strip()) < 8:
            raise Refused("A problem needs evidence: the command that you ran and what came out, or the file and line.")
        found = [about, problem.strip(), evidence.strip()]
        if found not in j.remarks:
            if len(j.remarks) >= 12:
                raise Refused("That is enough. Give your verdict.")
            self.emit(("job.finding", {"id": j.id, "by": j.agent, "found": found}))
        return {"text": f"Noted as number {len(j.remarks)}. Go on, or give your verdict."}

    def do_verdict(self, agent: str, attempt: int, answer: str, text: str, grade: str | int = "") -> dict:
        """The answer of a verifier or judge."""
        a, j = self._my_job(agent, attempt, VERIFY, JUDGE)
        answer, text = answer.strip().lower(), text.strip()
        if answer not in ("pass", "fail"):
            raise Refused("answer is pass or fail.")
        if not text:
            raise Refused("Say in one to three sentences what you tried. The user reads it.")
        if answer == "fail" and not j.remarks:
            raise Refused("Call finding first, once for each problem, so that the author knows what to do.")
        done: Draft = ("task.done", {"id": j.id, "summary": text})
        if j.kind == VERIFY:
            self._verified(a, j, answer == "pass", text, done)
        else:
            points = re.search(r"\d+", str(grade))
            if not points or int(points[0]) > 10:
                raise Refused("As a judge you also give a grade from 0 to 10.")
            self._graded(a, j, answer == "pass", text, int(points[0]), done)
        return {"text": "Thank you. End your turn."}

    def _verified(self, a: Agent, j: Task, ok: bool, text: str, done: Draft) -> None:
        t, found = self.state.tasks[j.about], [list(x) for x in j.remarks]
        if ok:
            self.emit(done, ("task.verified", {"id": t.id, "by": a.code, "commit": j.commit, "text": text, "remarks": found}))
        elif t.looks < workflow.VERIFY_ROUNDS:
            why, facts = texts.sent_back(a.code, found), self._mistake(t, a.code, "; ".join(x[1] for x in found))
            self.emit(done, ("task.queued", {"id": t.id, "prefer": t.agent, "why": why, "looked": True, "remarks": found, **facts}))
        else:
            why = f"{a.code} still finds problems in {t.id} after {t.looks} rounds.\n" + "\n".join(f"{i}. {x[1]}\n   {x[2]}" for i, x in enumerate(found, 1))
            self.emit(done, ("task.changed", {"id": t.id, "remarks": found}), ("needs_you", {"kind": "findings", "text": why, "agent": a.code, "task": t.id}))

    def _graded(self, a: Agent, j: Task, ok: bool, text: str, grade: int, done: Draft) -> None:
        ask, found = self.state.asks[j.about], [list(x) for x in j.remarks]
        data = {"id": ask.id, "by": a.code, "text": text, "ok": ok, "grade": grade, "remarks": found}
        if ok:
            self.emit(done, ("ask.graded", data))
            return
        facts = self._mistake(ask, a.code, "; ".join(x[1] for x in found))
        if ask.sent_back < workflow.JUDGE_ROUNDS:
            back = [
                ("task.queued", {"id": t.id, "prefer": t.agent, "why": texts.sent_back(a.code, mine, graded=True), "remarks": mine})
                for t, mine in self._whose(ask, found)
            ]  # fmt: skip
            self.emit(done, ("ask.graded", {**data, "again": True, **facts}), *back)
            return
        why = f"{a.code} gives {ask.id} {grade} of 10 and says that it is not what you asked for. {text}\n" + "\n".join(f"{i}. {x[0]}: {x[1]}\n   {x[2]}" for i, x in enumerate(found, 1))
        self.emit(done, ("ask.graded", {**data, **facts}), ("needs_you", {"kind": "findings", "text": why, "agent": a.code, "data": {"ask": ask.id}}))

    def _whose(self, a: Ask, remarks: list[list[str]]) -> list[tuple[Task, list[list[str]]]]:
        """The judge's remarks, sorted by the task that can still solve them."""
        there = [t for t in workflow.tasks(self.state, a) if t.status in CHECKED]
        if not there:
            return []
        found: dict[str, list[list[str]]] = {}
        for x in remarks:
            found.setdefault(x[0] if any(t.id == x[0] for t in there) else there[-1].id, []).append(x)
        return [(self.state.tasks[name], mine) for name, mine in found.items()]

    def do_lesson(self, agent: str, attempt: int, text: str, replaces: str = "") -> dict:
        """One lesson. It takes effect only when you merge it."""
        a, j = self._my_job(agent, attempt, LESSONS)
        s, text = self.state, " ".join(text.split()).lstrip("-*# ").strip()
        known = [x for x in texts.known_lessons(s) if x not in {p["replaces"] for p in j.parts}]
        mine, numbers = [p["text"] for p in j.parts], texts.known_lessons(s)
        if text in mine:
            return {"text": "That is noted already."}
        if len(mine) >= workflow.NEW_LESSONS:
            raise Refused(f"At most {workflow.NEW_LESSONS} at a time. Call finish.")
        if not 10 <= len(text) <= workflow.LESSON_LENGTH:
            raise Refused(f"A lesson is one sentence of at most {workflow.LESSON_LENGTH} characters. This has {len(text)}.")
        if re.search(r"<!--|-->|<\w+|(?:^|[\s(`\"'])@\S|```|\]\(", text):
            raise Refused("Only plain text: no links, no @file, no comments and no HTML.")
        number = re.search(r"\d+", str(replaces))
        old = numbers[int(number[0]) - 1] if number and 1 <= int(number[0]) <= len(numbers) else ""
        if number and not old:
            raise Refused(f"There is no old lesson with number {number[0]}. Write none if it replaces nothing.")
        for other in [*known, *mine, *s.refused]:
            if other != old and _alike(text, other):
                raise Refused(f"There is one like it already: {other}" if other not in s.refused else f"The user did not want this one: {other}")
        if not old and len(known) + len(mine) >= workflow.MOST_LESSONS:
            raise Refused(f"There are {workflow.MOST_LESSONS} lessons already. Say with replaces which one is worth less than this.")
        self.emit(("job.part", {"id": j.id, "part": {"text": text, "replaces": old, "by": a.code}}))
        return {"text": f"Noted. {len(j.parts)} of {workflow.NEW_LESSONS}."}

    def _learned(self, j: Task, why: str = "") -> None:
        s, new = self.state, [] if why else list(j.parts)
        over: Draft = ("task.cancelled", {"id": j.id, "why": f"Left out: {why}."}) if why else ("task.done", {"id": j.id, "summary": f"{len(new)} new lessons."})
        drafts: list[Draft] = [over, ("lessons.learned", {"lessons": new, "used": len(s.mistakes)})]
        if new and (there := workflow.open_changes(s)):
            drafts.append(("task.changed", {"id": there.id, "recheck": True}))
        elif new:
            text = "Lessons from earlier work"
            drafts.append(("task.created", {"id": f"T{s.next_task}", "kind": RULES, "text": text, "priority": "low"}))
        self.emit(*drafts)

    def _leave_out(self, j: Task, why: str) -> None:
        """This step is not done. The work goes on, and says so."""
        over: Draft = ("task.cancelled", {"id": j.id, "why": f"Left out: {why}."})
        if j.kind == PLAN:
            self._planned(j, why=why)
        elif j.kind == VERIFY:
            self.emit(over, ("task.unverified", {"id": j.about, "why": why}))
        elif j.kind == JUDGE:
            self.emit(over, ("ask.ungraded", {"id": j.about, "why": why}))
        else:
            self._learned(j, why)

    def do_together(self, ask: str, heads: dict[str, str], commit: str = "", base: str = "", score: str = "", before: str = "", why: str = "") -> None:
        """All of an ask is in one commit now, and your score command has run on it."""
        a = self.state.asks[ask]
        now = {t.id: t.head for t in workflow.tasks(self.state, a) if t.status in CHECKED}
        if a.commit or a.ungraded or a.grade is not None or heads != now or not workflow.complete(self.state, a):
            return
        if why:
            self.emit(("ask.ungraded", {"id": a.id, "why": why}))
        else:
            self.emit(("ask.together", {"id": a.id, "commit": commit, "base": base, "score": score, "before": before}))

    def do_written(self, task: str, words: list[dict[str, str]], **work: Any) -> None:
        """The change with the lessons is ready. ``words`` are the ones in it that main does not have."""
        t = self.state.tasks[task]
        if t.status != QUEUED:
            return
        if words:
            self.emit(("task.written", {"id": t.id, "words": words, **work}))
        else:
            self.emit(("task.done", {"id": t.id, "unchanged": True, "summary": "main has these lessons already."}))

    def _clean(self, files: list[str], skip_bad: bool = False) -> list[str]:
        found: dict[str, str] = {}
        for file in files:
            try:
                path = paths.normalize(file)
                if path == "." or (skip_bad and re.search(r"[*?\[\] ]", path)):  # a folder, pattern or description
                    continue
                found.setdefault(paths.key(path), path)
            except paths.BadPath as error:
                if not skip_bad:
                    raise Refused(str(error)) from None
        return list(found.values())

    def _blocked(self, a: Agent, task: Task, wanted: list[str], before: int | None = None) -> dict[str, str]:
        """path -> what it waits for: another agent, or a merge because too much unmerged work is stacked already."""
        taken = locks.blockers(self.state, a.code, wanted, before)
        newer = self.state.newer(task, wanted)
        if newer and len(self.state.below(task, newer)) > DEPTH:
            for o in newer:
                changed = {paths.key(f) for f in self.state.tasks[o].changed}
                for p in wanted:
                    if paths.key(p) in changed:
                        taken.setdefault(p, f"a merge ({o})")
        return taken

    def _grant(self, a: Agent, task: Task, wanted: list[str], *also: Draft) -> None:
        new = [p for p in wanted if not locks.holds(self.state, p, a.code)]
        if new or a.code in self.state.claims:
            numbers = [[p, self.state.next_lock + i] for i, p in enumerate(new)]
            newer = self.state.newer(task, wanted)  # a lock comes with the newest finished version
            takein: list[Draft] = [("task.takein", {"id": task.id, "takein": newer})] if newer else []
            self.emit(("lock.granted", {"agent": a.code, "task": task.id, "files": numbers}), *takein, *also)

    # ---- results of slow work --------------------------------------------------------------

    def do_prepared(self, task: str, attempt: int, agent: str, stale: list[str] | None = None, problem: str = "", why: str = "",
                    found: list[dict] | None = None, **work: Any) -> None:  # fmt: skip
        """The agent's workspace now holds this task, or could not be prepared."""
        t = self.state.tasks[task]
        if stale:
            self.emit(("agent.stale", {"code": agent, "files": stale}))
        if t.status != OFFERED or t.attempt != attempt:
            return
        if problem == "secret":  # something from the task before; others can take this one
            self.emit(("task.queued", {"id": t.id, "why": t.message}))
            self._ask_about_secret(agent, None, found or [], blocks=True)
        elif problem and t.job:  # your own setup command fails for everyone
            self._leave_out(t, f"the workspace could not be prepared ({texts.cut(' '.join(why.split()), 200)})")
        elif problem:
            self.emit(("task.held", {"id": t.id, "why": why, "reason": problem}))
        else:
            self.emit(("task.prepared", {"id": t.id, **work}))

    def do_merged_in(self, task: str, attempt: int, takein: list[str], stale: list[str], **work: Any) -> None:
        t = self.state.tasks[task]
        if stale and t.agent:
            self.emit(("agent.stale", {"code": t.agent, "files": stale}))
        if t.attempt == attempt and t.status == ACTIVE:
            self.emit(("task.merged_in", {"id": t.id, "takein": takein, **work}))

    def do_blocked_by_secret(self, task: str, attempt: int, found: list[dict]) -> None:
        """Newer work cannot be merged in, because the agent's own work cannot be saved. It gives the files back for now."""
        t = self.state.tasks[task]
        if t.attempt != attempt or t.status != ACTIVE or not t.takein:
            return
        changed = {paths.key(f) for o in t.takein if o in self.state.tasks for f in self.state.tasks[o].changed}
        files = [lock.path for lock in self.state.locks_of(t.id) if paths.key(lock.path) in changed]
        self._ask_about_secret(t.agent, t.id, found)
        where = ", ".join(f"{f['path']} line {f['line']} ({f['what']})" for f in found)
        text = f"Your work cannot be saved, because it contains something that looks like a key or password: {where}. Remove it. Then edit {', '.join(files)} again; you do not hold it until then."
        self.emit(
            ("lock.released", {"agent": t.agent, "files": files}), ("task.merged_in", {"id": t.id, "takein": t.takein}),
            ("message.sent", {"from": "synapse", "to": t.agent, "text": text, "wake": True}),
        )  # fmt: skip

    def do_outside(self, task: str, head: str) -> None:
        """You, or someone else, pushed to the pull request. That becomes part of the work and is checked too."""
        t = self.state.tasks[task]
        if t.status in CHECKED and t.head != head:
            text = f"Someone pushed to the pull request of {t.id}. The new version is checked."
            late = "someone pushed to its pull request"
            self.emit(("task.updated", {"id": t.id, "head": head, "outside": late}), ("task.changed", {"id": t.id, "recheck": True}), ("notice", {"text": text}))

    def do_saved(self, agent: str, task: str, head: str = "", left: bool = False, found: list[dict] | None = None) -> None:
        """The work in an agent's workspace is committed. ``left``: the task no longer belongs to this agent."""
        a, t = self.state.agents[agent], self.state.tasks[task]
        if found:
            self._ask_about_secret(agent, task, found, blocks=left)
        elif left or (head and head != t.saved and t.agent == a.code):
            self.emit(("task.saved", {"id": t.id, "agent": a.code, "head": head, "left": left}))

    def _ask_about_secret(self, agent: str, task: str | None, found: list[dict], blocks: bool = False) -> None:
        allow = [f["print"] for f in found]
        if any(x.kind == "secret" and x.data["allow"] == allow and (not blocks or self.state.agents[agent].blocked) for x in self.state.approvals.values()):
            return
        where = "; ".join(f"{f['path']} line {f['line']}: {f['what']}" if f["line"] else f"{f['path']}: {f['what']}" for f in found[:5])
        text = f"This looks like something that must not be saved or published: {where}. Approve only if that is wrong."
        text += " If you deny, these files are set aside and the rest is saved." if blocks else " Its agent was told to remove it."
        self.emit(("needs_you", {"kind": "secret", "text": text, "agent": agent, "task": task, "data": {"allow": allow}, "blocks": blocks}))

    def do_claim_changed(self, task: str, attempt: int, files: list[str]) -> dict:
        """Lock what a finished task really changed, for example through a command. Returns what others hold."""
        t = self.state.tasks[task]
        if t.status != CHECKING or t.attempt != attempt:
            raise Refused("This check is out of date.")
        a = self.state.agents[t.agent]
        taken = locks.blockers(self.state, a.code, files)
        if not taken:
            self._grant_changed(a, t, files)
        return {"taken": taken}

    def _grant_changed(self, a: Agent, t: Task, files: list[str]) -> None:
        new = [[f, self.state.next_lock + i] for i, f in enumerate(f for f in files if not locks.holds(self.state, f, a.code))]
        if new:
            self.emit(("lock.granted", {"agent": a.code, "task": t.id, "files": new}))

    def do_checked(self, task: str, attempt: int, ok: bool, why: str = "", reason: str = "", unchanged: bool = False,
                   stale: list[str] | None = None, takein: list[str] | None = None, found: list[dict] | None = None, **work: Any) -> None:  # fmt: skip
        t = self.state.tasks[task]
        if stale and t.agent:
            self.emit(("agent.stale", {"code": t.agent, "files": stale}))
        if t.status != CHECKING or t.attempt != attempt:
            return  # cancelled, reassigned or checked again meanwhile
        a, more = self.state.agents[t.agent], {"takein": takein or []}
        if found:
            self._ask_about_secret(a.code, t.id, found)
        if ok:
            self.emit(("task.done", {"id": t.id, "unchanged": True, "agent": a.code}) if unchanged else ("task.passed", {"id": t.id, **work}))
        elif reason:  # the project's own tests are broken, or too much is stacked: not this agent's fault
            self.emit(("task.held", {"id": t.id, "why": why, "reason": reason, **more}))
        elif t.rounds + 1 >= ROUNDS:
            self.emit(("task.held", {"id": t.id, "why": f"It failed its checks {ROUNDS} times. Last reason: {why}", "reason": "failed", **more}))
        elif a.stopped:
            self.emit(("task.held", {"id": t.id, "why": f"You stopped it. {why}", "reason": "stopped", "ask": False, **more}))
        elif a.closed:
            self.emit(("task.queued", {"id": t.id, "why": why, "counts": True, "prefer": a.code, **more}))
        else:
            self.emit(("task.returned", {"id": t.id, "why": why, "code": self.secret(), **more, **self._mistake(t, "the checks", why)}))

    def do_updated(self, task: str, old: str, ok: bool, why: str = "", reason: str = "", takein: list[str] | None = None,
                   rebuild: bool = False, **work: Any) -> None:  # fmt: skip
        """Finished work was brought up to date with what it is built on, or no longer fits."""
        t = self.state.tasks[task]
        if t.status not in CHECKED or t.head != old:
            return
        if ok and t.kind == RULES and not work.get("words"):
            self.emit(("task.done", {"id": t.id, "unchanged": True, "summary": "main has these lessons already."}))
        elif ok:
            self.emit(("task.updated", {"id": t.id, **work}))
        elif t.kind == RULES:
            self.emit(("task.cancelled", {"id": t.id, "why": why, "rewrite": True}))
        else:
            self._send_back(t, why, reason, takein=takein or [], rebuild=rebuild)

    def do_send_back(self, task: str, commit: str, why: str, takein: list[str] | None = None) -> None:
        """GitHub found a problem with this commit. Each commit counts only once."""
        t = self.state.tasks[task]
        if t.status in CHECKED and t.pushed == commit and commit not in t.sent:
            if t.kind == RULES:  # it only has to be written again on the newest main
                self.emit(("task.changed", {"id": t.id, "recheck": True}))
                return
            facts = {} if takein else self._mistake(t, "GitHub", why)
            self._send_back(t, why, "", takein=takein or [], commit=commit, **facts)

    def _send_back(self, t: Task, why: str, reason: str, **more: Any) -> None:
        if reason or t.rounds + 1 >= ROUNDS:
            why = why if reason else f"It was sent back {ROUNDS} times. Last reason: {why}"
            self.emit(("task.held", {"id": t.id, "why": why, "reason": reason or "failed", **more}))
        else:
            self.emit(("task.queued", {"id": t.id, "why": why, "prefer": t.agent, "counts": True, **more}))

    def do_in_review(self, task: str, head: str = "", pr: int = 0, url: str = "") -> None:
        t = self.state.tasks[task]
        if t.status in CHECKED and t.head == head:
            self.emit(("task.in_review", {"id": task, "head": head, "pr": pr, "url": url}))

    def do_merged(self, task: str) -> None:
        if self.state.tasks[task].status not in OVER:
            self.emit(("task.done", {"id": task}))

    def do_rejected(self, task: str) -> None:
        t = self.state.tasks[task]
        if t.status not in OVER:
            facts = self._mistake(t, "you", f"You closed the pull request without merging it: {t.title}")
            self.emit(("task.cancelled", {"id": task, "why": "You closed its pull request.", "outside": True, **facts}))

    def do_tidied(self, task: str) -> None:
        self.emit(("task.tidied", {"id": task}))

    def do_main(self, commit: str) -> None:
        """The main branch moved, so work that only waited for that can go on."""
        if commit == self.state.main:
            return
        self.emit(("main.moved", {"commit": commit}))
        for t in self.state.tasks.values():
            if t.status == HELD and t.held_for in ("broken", "merge"):
                why = "main has changed, so it is tried again. If your part needs no change, accept it and finish straight away."
                self.emit(("task.queued", {"id": t.id, "why": why, "prefer": t.agent, "again": True}))

    def do_number(self, next: int, asks: int = 0) -> None:
        """The repository already has branches from an earlier Synapse, so numbers continue after them."""
        if next > self.state.next_task or asks > self.state.next_ask:
            self.emit(("tasks.numbered", {"next": next, "asks": asks}))

    def do_tell(self, text: str) -> None:
        self.emit(("notice", {"text": text}))

    def do_need(self, kind: str, text: str, data: dict) -> None:
        if not any(a.kind == kind for a in self.state.approvals.values()):
            self.emit(("needs_you", {"kind": kind, "text": text, "data": data}))

    def do_records(self, pr: int) -> None:
        if pr != self.state.records_pr:
            self.emit(("records.saved", {"pr": pr}))

    def do_dropped(self, agent: str) -> None:
        self.emit(("agent.workspace", {"code": agent, "path": ""}))

    def do_open_failed(self, agent: str, why: str) -> None:
        if self.state.agents[agent].opening:
            self.emit(("agent.closed", {"code": agent}), ("notice", {"text": f"{agent} could not be opened: {why}"}))

    def jobs(self) -> list[tuple[str, str, int]]:
        """Slow work that is needed right now: (what, agent or task, attempt)."""
        s, found = self.state, []
        for t in s.tasks.values():
            if t.status == OFFERED and t.prepared != t.attempt:
                found.append(("prepare", t.id, t.attempt))
            elif t.status == ACTIVE and t.takein:
                found.append(("merge", t.id, t.attempt))
            elif t.status == CHECKING and (t.agent in self.here or s.agents[t.agent].closed or s.agents[t.agent].stopped):
                found.append(("check", t.id, t.attempt))
            elif t.status in CHECKED:
                if s.outdated(t):
                    found.append(("update", t.id, t.attempt))
                elif not t.stack and (t.pushed != t.head or t.retell or t.status == PASSED) and (t.status == IN_REVIEW or workflow.cleared(s, t)):
                    found.append(("publish", t.id, t.attempt))
            elif t.kind == RULES and t.status == QUEUED:
                found.append(("write", t.id, t.attempt))
            elif t.tidy:
                found.append(("tidy", t.id, t.attempt))
        for ask in s.asks.values():
            if ask.cancelled or ask.commit or ask.ungraded or ask.grade is not None or not (workflow.wants_score(s) or workflow.wants_judge(s, ask)):
                continue
            if workflow.complete(s, ask):
                found.append(("gather", ask.id, ask.sent_back))
        for a in s.agents.values():
            if a.unsaved and not a.blocked:
                found.append(("save", a.code, 0))
            if (a.stopping or a.removed or a.fresh) and a.opened_by_synapse and not a.closed and not a.opening:
                found.append(("close", a.code, 0))
            elif a.opening and a.opened_by_synapse and not a.removed and not s.shut_down:
                found.append(("open", a.code, 0))
            elif a.removed and a.workspace and not a.unsaved and (a.closed or not a.opened_by_synapse):
                found.append(("drop", a.code, 0))
            if not a.workspace and not a.simulated and not a.removed and not s.shut_down:
                found.append(("workspace", a.code, 0))
        return found

    # ---- what follows by itself ---------------------------------------------------------------

    def settle(self) -> None:
        """Repeat until nothing more follows from the current state."""
        if self.state.shut_down:
            return
        while self._step():
            pass

    def _step(self) -> bool:
        s = self.state
        before = s.seq
        waiting = self._timers()
        for t in list(s.tasks.values()):
            dropped = [d for d in t.deps if s.tasks[d].status == CANCELLED]
            if t.status == QUEUED and dropped:
                self.emit(("task.held", {"id": t.id, "why": f"It was waiting for {dropped[0]}, which was cancelled.", "reason": "cancelled"}))
            gone = [o for o in t.stack if s.tasks[o].status == CANCELLED]
            if gone and not t.rebuild and t.status not in OVER and t.status not in CHECKED:  # finished work is rebuilt beside the loop
                why = f"{gone[0]}, which this was built on, was dropped. Your copy is rebuilt without it."
                if t.status in ASSIGNED:
                    self.emit(("task.queued", {"id": t.id, "why": why, "prefer": t.agent, "rebuild": True}))
                else:
                    self.emit(("task.changed", {"id": t.id, "rebuild": True}))
            if t.recover and not any(a.unsaved == t.id for a in s.agents.values()):
                ended = "merged" if t.status == DONE else "closed"
                why = f"You {ended} {t.id} while newer work on it was under way. Approve to continue that work as a new task. The branch is kept either way."
                self.emit(("task.recovered", {"id": t.id, "why": why if t.saved != t.head else ""}))
        for key in [k for k, age in waiting.items() if k[0] == "offer" and age >= ACCEPT_WITHIN]:
            self._missed(s.tasks[key[1]])
        for claim in sorted(s.claims.values(), key=lambda c: c.seq):
            if claim.agent in s.claims and not self._blocked(s.agents[claim.agent], s.tasks[claim.task], claim.paths, claim.seq):
                held = [p.removeprefix(RESOURCE) for p in claim.paths]
                text = f"You now hold {', '.join(held)}. Your copy has the newest finished version, so read it again before you edit. Continue with {claim.task}."
                wake = ("message.sent", {"from": "synapse", "to": claim.agent, "text": text, "wake": True})
                self._grant(s.agents[claim.agent], s.tasks[claim.task], claim.paths, wake)
        if circle := locks.find_circle(locks.wait_graph(s)):
            self._break(circle)
        for key in [k for k, age in waiting.items() if k[0] == "you" and age >= FILES_WAIT_FOR_YOU]:
            a = s.agents[key[1]]
            wanted = {paths.key(p) for c in s.claims.values() if c.agent != a.code for p in c.paths}
            if a.task and s.tasks[a.task].status == ACTIVE and any(paths.key(lock.path) in wanted for lock in s.locks_of(a.task)):
                self._hold(s.tasks[a.task], f"{a.code} waited 15 minutes for {key[2]} while others needed its files.", "approval")
        for a in s.present():
            self._look_after(a)
        self._workflow(waiting)
        self._route(waiting)
        return s.seq != before

    def _workflow(self, waiting: dict[tuple, float]) -> None:
        """The next step of every ask. Nothing here asks an AI: all of it follows from facts."""
        s = self.state
        for j in [t for t in s.tasks.values() if t.job and t.status not in OVER]:
            if why := workflow.pointless(s, j):
                self.emit(("task.cancelled", {"id": j.id, "why": why}))
            elif j.status == HELD:
                continue  # a stranger's issue that you have not read yet
            elif why := workflow.nobody(s, j):
                if j.status == QUEUED or why == workflow.OFF:
                    self._leave_out(j, why)
            elif waiting.get(("nobody", j.id), 0) >= workflow.NOBODY:
                self._leave_out(j, f"nobody who could do it was available for {workflow.NOBODY // 60} minutes")
            elif waiting.get(("busy", j.id), 0) >= workflow.BUSY:
                self._leave_out(j, f"everyone who could do it was busy for {workflow.BUSY // 60} minutes")
        for t in list(s.tasks.values()):
            if t.ask and t.edits and t.status in CHECKED and not workflow.looked_at(s, t) and not workflow.dispute(s, t.id):
                if s.current(t) and not s.outdated(t) and not workflow.job_of(s, VERIFY, t.id):
                    last = next((j.agent for j in reversed(s.tasks.values()) if j.kind == VERIFY and j.about == t.id and j.status == DONE), None)
                    self._new_job(VERIFY, t.id, f"Verify {t.id}: {t.title}", t.priority, commit=t.head, **({"prefer": last} if last else {}))
        for a in list(s.asks.values()):
            if a.commit and a.grade is None and not a.ungraded and not a.cancelled and workflow.wants_judge(s, a) and workflow.complete(s, a) and not workflow.job_of(s, JUDGE, a.id):
                self._new_job(JUDGE, a.id, f"Grade {a.id}: {a.title}", a.priority, commit=a.commit, **({"prefer": a.graded_by} if a.graded_by else {}))
        if workflow.lessons_due(s):
            self._new_job(LESSONS, "", "Turn mistakes into lessons", "low")

    def _new_job(self, kind: str, about: str, text: str, priority: str, **more: Any) -> None:
        self.emit(("task.created", {"id": f"J{self.state.next_job}", "kind": kind, "about": about, "text": text, "priority": priority, **more}))

    def _break(self, circle: list[str]) -> None:
        """Agents wait for each other: the newest request gives way and continues after the others."""
        s = self.state
        loser = max((s.claims[c] for c in circle), key=lambda c: c.seq)
        others = [s.agents[c].task for c in circle if c != loser.agent]
        after = [t for t in others if t and not self._needs(t, loser.task)]
        why = f"It waited for {', '.join(others)} and they waited for it. It continues after them."
        self.emit(("task.queued", {"id": loser.task, "why": why, "prefer": loser.agent, "after": after}))

    def _timers(self) -> dict[tuple, float]:
        """How long each waiting condition has been true, counting only time that Synapse was running."""
        s = self.state
        true_now: list[tuple] = [("ready", t.id) for t in s.tasks.values() if s.ready(t)]
        true_now += [("offer", t.id, t.attempt) for t in s.tasks.values() if t.status == OFFERED and (t.id, t.attempt) in self.shown]
        if any(not a.closed and not a.stopped for a in s.present()):  # otherwise you are away, and nothing is skipped for that
            for j in [t for t in s.tasks.values() if t.kind in (VERIFY, JUDGE) and t.status == QUEUED]:
                true_now.append(("busy", j.id))
                if not any(workflow.available(a) for a in workflow.candidates(s, j)):
                    true_now.append(("nobody", j.id))
        for a in s.agents.values():
            if a.question:
                true_now.append(("you", a.code, f"your answer to: {s.approvals[a.question].text}"))
            elif a.permission:
                true_now.append(("you", a.code, f"your permission in its window: {a.permission}"))
            elif a.takeover:
                true_now.append(("you", a.code, "you to hand it back"))
            elif a.code in s.claims and not locks.blockers(s, a.code, s.claims[a.code].paths, s.claims[a.code].seq):
                true_now.append(("you", a.code, "a merge"))
        self.since = {key: self.since.get(key, self.clock) for key in true_now}
        return {key: self.clock - start for key, start in self.since.items()}

    def _look_after(self, a: Agent) -> None:
        """An agent that asks for nothing for a long time, though nothing explains it."""
        task = self.state.tasks.get(a.task or "")
        busy = a.code in self.here or a.code in self.running or a.closed or a.stopped or a.with_you or self._expects_something(a) or a.permission
        if not task or task.status != ACTIVE or task.takein or busy:
            self.heard[a.code] = self.clock
            self.advised.discard((a.code, "quiet"))
            return
        quiet = self.clock - self.heard.setdefault(a.code, self.clock)
        if quiet >= 2 * QUIET:
            self._hold(task, f"{a.code} did nothing for 30 minutes.", "stuck")
        elif quiet >= QUIET and (a.code, "quiet") not in self.advised:
            self.advised.add((a.code, "quiet"))
            self.emit(("notice", {"text": f"{a.code} has been quiet for 15 minutes. Look at its window: its CLI may be asking something."}))

    def _still(self, task: str, agent: str, at: float) -> bool:
        """Does the task still wait for this agent, whose CLI starts again with another effort?"""
        t, a = self.state.tasks[task], self.state.agents[agent]
        there = (a.opening or not a.closed) and not (a.removed or a.stopped or a.paused or a.with_you or a.task)
        return there and self.state.ready(t) and t.pinned in (None, a.code) and self.clock - at < SWITCH_WITHIN

    def _route(self, waiting: dict[tuple, float]) -> None:
        s = self.state
        able = [a for a in s.present() if not (a.stopped or a.paused or a.closed or a.with_you or a.unsaved or a.fresh)]
        free = [a for a in able if a.code in self.here and not a.task]
        busy = [a for a in able if a.task]
        between = [a for a in able if not a.task and a.code not in self.here]
        opening = [a for a in s.present() if a.opening and not a.paused]
        waited = {key[1]: age for key, age in waiting.items() if key[0] == "ready"}
        self.booked = {t: (code, at, why) for t, (code, at, why) in self.booked.items() if self._still(t, code, at)}
        for choice in router.choose(s, free, busy, waited, {a.code for a in [*between, *opening]}, {t: code for t, (code, _, _) in self.booked.items()}):
            task, a = s.tasks[choice.task], s.agents[choice.agent]
            level, booked = efforts.target(s, task, a), self.booked.pop(task.id, None)
            if booked:
                choice.why = booked[2]
            elif level != a.level and a.cli == "opencode":
                self.retold.add(a.code)
                self.emit(("agent.level", {"code": a.code, "level": level}))
            elif level != a.level:
                self.booked[task.id] = (a.code, self.clock, choice.why)
                self.here.discard(a.code)
                self.emit(("agent.level", {"code": a.code, "level": level, "restart": True, "task": task.id}))
                continue
            new = [d for d in task.deps if s.current(s.tasks[d]) and d not in s.below(task)]  # it builds on what it waited for
            data = {"id": task.id, "agent": choice.agent, "why": choice.why, "code": self.secret(), "takein": new}
            self.emit(("task.offered", data))


def _alike(a: str, b: str) -> bool:
    """Do two lessons say nearly the same?"""
    one, two = set(router.words(a)), set(router.words(b))
    return bool(one and two) and len(one & two) / len(one | two) >= 0.7
