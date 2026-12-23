"""The state as plain data for the page, and only what changed since the page last heard from us.

Words come from ``tui.views``, so both interfaces say the same. Its colours are
turned into names here, because the page has a dark and a light look.
"""

from __future__ import annotations

import platform
import re
from collections.abc import Iterable
from typing import Any

from rich.text import Text

from synapse.agents.adapters import ADAPTERS
from synapse.core import effort, locks, workflow
from synapse.core.settings import CHOICES, SETTINGS, STEPS, items, resources, value
from synapse.core.state import (
    ACTIVE, CANCELLED, CHECKING, CLOSED, DONE, HELD, IDLE, IN_REVIEW, OFFERED, OVER, PASSED, QUEUED, STOPPED, WAITING,
    WITH_YOU, WORKING, Agent, Approval, Ask, State, Task,
)  # fmt: skip
from synapse.tui import views

FINISHED_KEPT = 200  # finished tasks that the page knows about; older ones are in the history
REPLIES, REPLY_SHOWN = 8, 3600  # how many replies the page gets, and for how many seconds a reply is news
_STATES = {WORKING: "go", WAITING: "wait", WITH_YOU: "yours", STOPPED: "stop", CLOSED: "off", CHECKING: "check", PASSED: "pass", IDLE: "dim"}
_CLASSES = {views.STATE_COLOURS[state]: name for state, name in _STATES.items()} | {views.DIM: "dim"} | {colour: cli for cli, colour in views.CLI_COLOURS.items()}
_NAMED = re.compile(r"\b[TAJ]\d+\b")
_COMMAND = re.compile(r" \(/\w+(?: \d+)?\)")  # "asks you (/answer 3)": here you answer beside it

Piece = list[str]  # [text, names of its looks, "agent", "task" or "ask" if it can be clicked]


# ---- texts ------------------------------------------------------------------------------


def _class(style: Any) -> str:
    return " ".join("b" if word == "bold" else _CLASSES.get(word, "") for word in str(style).split() if word == "bold" or word in _CLASSES)


def pieces(text: Text | str, state: State) -> list[Piece]:
    """A styled text as [text, look, link] pieces. The page shows them as text, whatever is in them."""
    if isinstance(text, str):
        text = Text(text)
    plain, found = text.plain, []
    cuts = sorted({0, len(plain), *(min(x, len(plain)) for span in text.spans for x in (span.start, span.end))})
    for start, end in zip(cuts, cuts[1:], strict=False):
        look = next((_class(s.style) for s in reversed(text.spans) if s.start <= start and end <= s.end), "")
        part = views.clean(plain[start:end])
        if part in state.agents:
            found.append([part, look, "agent"])
            continue
        at = 0
        for m in _NAMED.finditer(part):
            if kind := "task" if m[0] in state.tasks else "ask" if m[0] in state.asks else "":
                found += [[part[at : m.start()], look], [m[0], look, kind]]
                at = m.end()
        found.append([part[at:], look])
    return [p for p in found if p[0]]


def lines(text: Text | str, state: State) -> list[list[Piece]]:
    out: list[list[Piece]] = [[]]
    for part, *rest in pieces(text, state):
        first, *more = part.split("\n")
        if first:
            out[-1].append([first, *rest])
        out += [[[line, *rest]] if line else [] for line in more]
    return out


# ---- things --------------------------------------------------------------------------------


def _doing(s: State, a: Agent) -> str:
    text = views.doing(s, a)
    return "" if text.startswith("/resume") else _COMMAND.sub("", text)  # there is a button for that


def _mood(s: State, a: Agent, status: str, task: Task | None) -> str:
    """What its cell looks like."""
    if status == STOPPED:
        return "stopped"
    if status == CLOSED:
        return "opening" if a.opening else "closed"
    if status == WITH_YOU:
        return "yours"
    if a.question or a.permission:
        return "needs"
    if a.code in s.claims:
        return "waiting"
    if task and task.status == CHECKING:
        return "checking"
    return "working" if status == WORKING else "offered" if task else "idle"


def agent(s: State, a: Agent, now: float) -> dict[str, Any]:
    status, task, claim = s.status_of(a), s.tasks.get(a.task or ""), s.claims.get(a.code)
    name, _, digits = a.code.rpartition("-")
    last = s.tasks[a.history[-1]] if not task and a.history else None
    return {
        "code": a.code, "name": name, "digits": digits, "cli": a.cli, "cli_name": ADAPTERS[a.cli].NAME if a.cli in ADAPTERS else a.cli,
        "model": views.one_line(a.model, 60), "status": status, "mood": _mood(s, a, status, task),
        "effort": effort.says(a), "chosen": a.effort, "levels": a.levels if effort.switchable(a) else [], "doing": _doing(s, a),
        "since": views.span(now - task.started_at) if task and task.started_at else "",
        "lost": a.lost and not a.removed, "window": not (a.closed or a.simulated or a.opening and not a.pid), "paused": a.paused, "simulated": a.simulated, "stopping": a.stopping,
        "computer": "this computer" if a.computer in ("", platform.node()) else views.one_line(a.computer, 40),
        "role": views.one_line(a.role, 300), "done": a.done,
        "task": {"id": task.id, "text": views.one_line(task.text, 200)} if task else None,
        "last": {"id": last.id, "text": views.one_line(last.text, 200), "status": last.status, "reply": views.one_line(last.reply, 300)} if last else None,
        "files": [views.one_line(lock.path, 200) for lock in s.locks.values() if lock.agent == a.code],
        "waits": sorted(set(locks.blockers(s, a.code, claim.paths, claim.seq).values())) if claim else [],
        "goal": views.one_line(task.done_when, 200) if task else "",
        "notes": [[views.clock(at), views.one_line(text, 200)] for at, who, text in task.notes[-6:] if who == a.code] if task else [],
    }  # fmt: skip


def _note(s: State, t: Task) -> str:
    """One line about a task, below its title."""
    if t.status == QUEUED:
        return views.why_waiting(s, t)
    if t.status in (HELD, CANCELLED):
        return t.message
    if t.reply:
        return t.reply
    if t.status == PASSED and (why := workflow.passed_not_shown(s, t)):
        return why
    if t.status == PASSED:
        return f"finished, waits until you merge {', '.join(t.stack)}" if t.stack else "its pull request is being opened"
    if t.status == IN_REVIEW:
        return t.result + (f" Tested with {', '.join(t.tested_with)}." if t.tested_with else "")
    if t.status in (ACTIVE, CHECKING):
        return t.notes[-1][2] if t.notes else ""
    return t.summary if t.status == DONE else ""


def link(t: Task) -> str:
    """Where you can see its pull request. Only a web address over https counts as one."""
    return t.url if re.fullmatch(r"https://[\w.-]+(?::\d+)?/[^\s\x00-\x1f\\\"'<>]*", t.url) else ""


def _marks(s: State, t: Task) -> dict[str, Any]:
    """What others said about finished work. Never empty words: verified and by whom, or not verified and why."""
    a = s.asks.get(t.ask)
    several = bool(a and len(a.tasks) > 1)
    about = [workflow.grade_of(s, a), workflow.score_of(a)] if a else []
    return {"ask": t.ask if several else None, "verified": views.one_line(workflow.verdict_on(s, t), 300) if t.status in (PASSED, IN_REVIEW, DONE) else "", "whole": views.one_line(", ".join(filter(None, about)), 300)}


def task(s: State, t: Task) -> dict[str, Any]:
    return {
        "id": t.id, "text": views.one_line(t.text, 240), "status": t.status, "look": _class(views.STATE_COLOURS[t.status]),
        "agent": t.agent if t.agent and t.status not in (QUEUED, CANCELLED) else None, "question": t.question, "priority": t.priority,
        "note": views.one_line(_note(s, t), 300), "waits": s.waiting_for(t), "stack": [o for o in t.stack if s.tasks[o].status not in OVER],
        "job": t.job, "sure": bool(t.verified), **_marks(s, t),
        "link": bool(link(t)), "merge": f"git merge synapse/{t.id}" if t.status == IN_REVIEW and not link(t) else "", "over": t.status in OVER,
    }  # fmt: skip


def ask(s: State, a: Ask) -> dict[str, Any]:
    """A prompt under way, with its six steps."""
    found = workflow.steps(s, a)
    at = next((x for how in ("yours", "now", "next") for x in found if x.how == how), found[-1])  # what it stands at
    return {
        "id": a.id, "text": views.one_line(a.text, 240), "priority": a.priority, "tasks": len(a.tasks), "yours": at.how == "yours",
        "steps": [[x.name, workflow.NAMES[x.name], x.how, views.one_line(x.text, 300)] for x in found],
        "at": workflow.NAMES[at.name], "now": views.one_line(at.text, 200) or ("comes next" if at.how == "next" else ""),
    }  # fmt: skip


def replies(s: State, now: float) -> list[dict[str, Any]]:
    """What agents answered lately, in full. Newest last."""
    found = [t for t in s.tasks.values() if t.reply and t.agent and now - (t.ended_at or 0) < REPLY_SHOWN]
    found.sort(key=lambda t: t.ended_at or 0)
    return [
        {"id": t.id, "to": t.group or t.id, "agent": t.agent, "question": views.one_line(t.text, 300), "text": views.in_full(t.reply), "at": views.clock(t.ended_at or 0)}
        for t in found[-REPLIES:]
    ]


_TITLES = {"question": "asks you", "secret": "may have written a password or key", "recovered": "has newer work", "records": "Records in a public repository", "config": "Commands from this project's settings",
           "plan": "made a plan for your prompt", "findings": "still finds fault with it"}  # fmt: skip


def approval(s: State, a: Approval) -> dict[str, Any]:
    yes, no = views.CHOICES.get(a.kind, ("allows it", "refuses it"))
    of = s.asks.get(a.data.get("ask", ""))
    title = "asks for a variable" if a.data.get("variable") else "is on hold" if a.kind == "held" else _TITLES.get(a.kind, "needs a decision")
    return {
        "number": a.number, "kind": a.kind, "title": title, "text": views.clean(a.text)[:4000], "agent": a.agent, "task": a.task,
        "about": views.one_line(s.tasks[a.task].text if a.task in s.tasks else of.text if of else "", 160), "ask": of.id if of else None, "yes": yes, "no": no, "at": views.clock(a.at),
        "variable": views.one_line(a.data.get("variable", ""), 100),
    }  # fmt: skip


def files(s: State) -> dict[str, Any]:
    waiting = [{"agent": c.agent, "task": c.task, "paths": [views.one_line(p.removeprefix("resource:"), 200) for p in c.paths],
                "holders": sorted(set(locks.blockers(s, c.agent, c.paths, c.seq).values()))} for c in s.claims.values()]  # fmt: skip
    held = [{"path": views.one_line(x.path.removeprefix("resource:"), 200), "shared": x.path.startswith("resource:"), "agent": x.agent, "task": x.task}
            for x in sorted(s.locks.values(), key=lambda x: x.path)]  # fmt: skip
    return {"held": held, "waiting": waiting}


def settings(s: State) -> list[dict[str, Any]]:
    return [
        {"name": name, "value": views.clean(value(s.settings, name)), "meaning": meaning, "choices": list(CHOICES.get(name, ())),
         "several": [[x, x in items(value(s.settings, name))] for x in STEPS] if name == "skip" else None,
         "entries": [[k, views.clean(v)] for k, v in resources(value(s.settings, name)).items()] if name == "resource" else None}
        for name, (_, meaning) in SETTINGS.items()
    ]  # fmt: skip


def facts(s: State) -> dict[str, Any]:
    count = lambda *what: sum(t.status in what and not t.job for t in s.tasks.values())  # noqa: E731
    return {
        "goal": views.clean(s.goal), "records_pr": s.records_pr, "shutting": s.shut_down,
        "progress": count(ACTIVE, CHECKING, OFFERED), "waiting": count(QUEUED), "held": count(HELD), "merge": count(PASSED, IN_REVIEW), "done": count(DONE),
    }  # fmt: skip


# ---- what changed ------------------------------------------------------------------------------


class Picture:
    """Remembers what the page has, and finds the difference."""

    def __init__(self) -> None:
        self.has: dict[str, Any] = {}

    def whole(self, s: State, now: float) -> dict[str, Any]:
        self.has = {"agents": {}, "tasks": {}, "asks": {}, "approvals": {}}
        over = [t.id for t in s.tasks.values() if t.status in OVER][-FINISHED_KEPT:]
        return {"order": [], **self.change(s, over, now)}

    def change(self, s: State, touched: Iterable[str], now: float) -> dict[str, Any]:
        """``touched``: finished tasks that an event was about. Unfinished ones are always looked at."""
        known = {t for t in touched if t in s.tasks}
        parts = {
            "agents": {a.code: agent(s, a, now) for a in s.present()},
            "tasks": {t.id: task(s, t) for t in s.tasks.values() if t.status not in OVER or t.id in known},
            "asks": {a.id: ask(s, a) for a in s.asks.values() if not workflow.over(s, a)},
            "approvals": {str(n): approval(s, a) for n, a in s.approvals.items()},
        }
        out: dict[str, Any] = {}
        for name, new in parts.items():
            has = self.has[name]
            differs: dict[str, Any] = {k: v for k, v in new.items() if has.get(k) != v}
            if name != "tasks":  # tasks never disappear
                differs |= {k: None for k in has if k not in new}
            if differs:
                out[name] = differs
                has.update(differs)
                for k in [k for k, v in differs.items() if v is None]:
                    del has[k]
        for name, new in (("facts", facts(s)), ("files", files(s)), ("replies", replies(s, now)), ("settings", settings(s)), ("order", list(parts["agents"]))):
            if self.has.get(name) != new:
                self.has[name] = out[name] = new
        return out
