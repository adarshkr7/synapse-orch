"""What the state looks like in words. Used by the interface and by ``synapse status`` and ``synapse report``."""

from __future__ import annotations

import re
import time
from typing import Any
from collections.abc import Iterable

from rich.text import Text

from synapse.core import effort, locks, workflow
from synapse.core.log import Event
from synapse.core.state import (
    ACTIVE, CANCELLED, CHECKING, CLOSED, DONE, HELD, IDLE, IN_REVIEW, JUDGE, LESSONS, OFFERED, PASSED, PLAN, QUEUED, RULES, STOPPED,
    VERIFY, WAITING, WITH_YOU, WORKING, Agent, Ask, State, Task,
)  # fmt: skip

CLI_COLOURS = {"claude": "#e08a5b", "codex": "#4cc2a0", "antigravity": "#6ea8fe", "opencode": "#e58ac0"}
STATE_COLOURS = {
    IDLE: "#8b93a7", WORKING: "#7ee787", WAITING: "#f2cc60", WITH_YOU: "#d2a8ff", STOPPED: "#ff7b72", CLOSED: "#6e7681",
    QUEUED: "#8b93a7", OFFERED: "#8b93a7", ACTIVE: "#7ee787", CHECKING: "#79c0ff", PASSED: "#56d4dd", IN_REVIEW: "#56d4dd",
    DONE: "#7ee787", HELD: "#ff7b72", CANCELLED: "#6e7681",
}  # fmt: skip
DIM = "#8b93a7"
STEPS = {"done": ("✓", "#7ee787"), "now": ("●", "#79c0ff"), "next": ("○", DIM), "out": ("–", DIM), "yours": ("!", "#f2cc60")}
JOB = {PLAN: ("plan", "plans"), VERIFY: ("verify", "verifies"), JUDGE: ("grade", "grades"), LESSONS: ("collect", "collects")}

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069]")


def clean(text: str) -> str:
    """Agents' text must not be able to move the cursor, change colours or hide things."""
    return _CONTROL.sub("", re.sub(r"\x1b(?:\[[0-9;?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?|.)", "", text))


def in_full(text: str) -> str:
    """Everything, with its lines."""
    return "\n".join(clean(line).rstrip() for line in text.strip().splitlines())


def one_line(text: str, width: int = 100) -> str:
    text = " ".join(clean(text).split())
    return text if len(text) <= width else text[: width - 1].rstrip() + "…"


def span(seconds: float) -> str:
    minutes = int(max(0, seconds) // 60)
    if minutes < 1:
        return "just now"
    return f"{minutes} min" if minutes < 60 else f"{minutes // 60} h {minutes % 60} min"


def colour(agent: Agent | None) -> str:
    return CLI_COLOURS.get(agent.cli, "white") if agent else "white"


def reopen(a: Agent) -> str:
    """The command that continues a session which you opened yourself."""
    from synapse.agents.adapters import ADAPTERS

    return ADAPTERS[a.cli].reopen(a.session) if a.cli in ADAPTERS else ""


def set_effort(a: Agent, level: str) -> str:
    """What to type in a session that you opened yourself."""
    from synapse.agents.adapters import ADAPTERS

    return ADAPTERS[a.cli].set_effort("" if level.lower() == effort.DEFAULT else level.lower()) if a.cli in ADAPTERS else ""


def name(state: State, code: str | None) -> tuple[str, str]:
    return (code or "nobody", f"bold {colour(state.agents.get(code or ''))}")


def doing(state: State, a: Agent) -> str:
    """One line about right now. For anything that waits, the reason."""
    status, task = state.status_of(a), state.tasks.get(a.task or "")
    if status == WAITING:
        if claim := state.claims.get(a.code):
            who = locks.blockers(state, a.code, claim.paths, claim.seq)
            if not who:
                return "waiting until you merge something, because too much is built on it already"
            return "waiting for " + ", ".join(f"{path.removeprefix('resource:')}, held by {other}" for path, other in who.items())
        if a.permission:
            return f"asks for your permission in its window (/show {a.code[-4:]}): {one_line(a.permission, 80)}"
        if a.question and a.question in state.approvals:
            asked = state.approvals[a.question]
            return f"asks you ({'/approvals' if asked.data.get('variable') else f'/answer {a.question}'}): {one_line(asked.text, 80)}"
        return "waiting for its checks"
    if status == STOPPED:
        return "stopping at its next step" if a.stopping else "/resume continues"
    if status == CLOSED:
        if a.opening:
            return "opening its window"
        return "/resume opens it again" if a.opened_by_synapse else f"open it again with: {reopen(a)}"
    if a.takeover:
        return "you have control, type synapse resume in it to hand it back"
    if task and task.status == OFFERED:
        return "reading its task" if task.prepared == task.attempt else "getting its copy of the project ready"
    if task and task.status == ACTIVE and task.takein:
        return "newer work is being merged into its copy"
    if status == WORKING:
        return one_line(a.note, 80) or "getting started"
    return ""


def brief(state: State, now: float) -> Text:
    out = Text()
    people = state.present()
    if not people:
        return Text("No agents yet. Open one with /add claude, codex, antigravity or opencode.", style=DIM)
    for a in people:
        status, task = state.status_of(a), state.tasks.get(a.task or "")
        out.append(f"{a.code:<26}", f"bold {colour(a)}")
        out.append(f"{one_line(a.computer, 20) or 'this computer':<20}", DIM)
        out.append(f"{status:<10}", STATE_COLOURS[status])
        if task and task.started_at:
            out.append(span(now - task.started_at), DIM)
        out.append(f"  effort {level}" if (level := effort.says(a)) else "", DIM)
        out.append(("  paused" if a.paused else "") + ("  simulated" if a.simulated else "") + "\n", DIM)
        if task:
            out.append(f"  {task.id}  {one_line(task.text, 90)}\n")
        if line := doing(state, a):
            out.append(f"  Now: {line}\n")
        if held := [lock.path for lock in state.locks.values() if lock.agent == a.code]:
            out.append(f"  Files: {clean(', '.join(held))}\n", DIM)
        if not task and a.history:
            last = state.tasks[a.history[-1]]
            out.append(f"  Last: {last.id}  {one_line(last.text, 80)} ({last.status})\n", DIM)
            if last.reply:
                out.append(f"  Reply: {one_line(last.reply, 200)}\n")
        out.append("\n")
    out.rstrip()
    return out


def agent_view(state: State, a: Agent, now: float) -> Text:
    out = Text()
    status = state.status_of(a)
    out.append(a.code, f"bold {colour(a)}")
    out.append(f"  {status}\n", STATE_COLOURS[status])
    rows = [("Model", a.model or "the one its CLI normally uses"), ("Effort", effort.says(a) or "whatever its CLI normally uses"), ("Computer", a.computer or "this computer"), ("Role", a.role or "none, set one with /role"), ("Joined", span(now - a.joined_at) + " ago"),
            ("Finished", f"{a.done} task{'s' * (a.done != 1)}"), ("Now", doing(state, a) or "ready for work")]  # fmt: skip
    for label, value in rows:
        out.append(f"{label:<10}", DIM)
        out.append(one_line(value.replace("just now ago", "just now"), 120) + "\n")
    if a.task:
        out.append("\n")
        out.append_text(task_view(state, state.tasks[a.task], now))
    elif replied := next((state.tasks[t] for t in reversed(a.history) if state.tasks[t].reply), None):
        out.append(f"\nReply to {replied.id}, {one_line(replied.text, 80)}\n", DIM)
        out.append(in_full(replied.reply) + "\n")
    if a.touched:
        out.append("\nRecently changed  ", DIM)
        out.append(", ".join(reversed(a.touched[-8:])))
    return out


def task_line(state: State, t: Task) -> Text:
    out = Text(f"{t.id:<5}")
    out.append(f"{t.status:<11}", STATE_COLOURS[t.status])
    out.append(one_line(t.text, 70))
    if t.agent and t.status not in (QUEUED, CANCELLED):
        out.append("  ")
        out.append(*name(state, t.agent))
    if t.priority != "normal":
        out.append(f"  {t.priority}", "bold")
    if t.status == QUEUED:
        out.append(f"  {why_waiting(state, t)}", DIM)
    if t.status == HELD:
        out.append(f"\n     {one_line(t.message, 110)}", DIM)
    if note := workflow.passed_not_shown(state, t) or workflow.verdict_on(state, t):
        out.append(f"\n     {one_line(note, 200)}", DIM)
    if t.reply:
        out.append(f"\n     {one_line(t.reply, 200)}")
    return out


def strip(state: State, a: Ask) -> Text:
    """The six steps of a prompt on one line."""
    out = Text()
    for step in workflow.steps(state, a):
        mark, style = STEPS[step.how]
        out.append(("  " if out else "") + mark, f"bold {style}")
        out.append(" " + workflow.NAMES[step.name], style)
    return out


def ask_line(state: State, a: Ask, width: int = 70) -> Text:
    """A prompt, how far it is, and why it stands where it stands."""
    out = Text(f"{a.id:<5}", "bold")
    out.append(one_line(a.text, width) + "\n     ")
    out.append_text(strip(state, a))
    for step in workflow.steps(state, a):
        if step.text and (step.how in ("now", "yours") or step.how == "out" and step.name in (VERIFY, JUDGE) and not workflow.over(state, a)):
            out.append(f"\n     {workflow.NAMES[step.name]}: ", STEPS[step.how][1])
            out.append(one_line(step.text, 160))
    return out


def ask_view(state: State, a: Ask) -> Text:
    out = Text(f"{a.id}\n", "bold")
    out.append(in_full(a.text) + "\n\n")
    for step in workflow.steps(state, a):
        mark, style = STEPS[step.how]
        out.append(f"{mark} {workflow.NAMES[step.name]:<8}", f"bold {style}")
        out.append((one_line(step.text, 300) or {"next": "comes later", "done": "done"}.get(step.how, "")) + "\n")
    if a.done_when:
        out.append("\nDone when  ", DIM)
        out.append(one_line(a.done_when, 400) + "\n")
    if a.verdict:
        out.append(f"\n{a.graded_by} about all of it  ", DIM)
        out.append(one_line(a.verdict, 600) + "\n")
    out.append_text(_found(a.remarks))
    for t in workflow.tasks(state, a):
        out.append("\n")
        out.append_text(task_line(state, t))
        if t.tried:
            out.append("\n     Tried: ", DIM)
            out.append(one_line(t.tried, 400))
        if t.remarks:
            out.append("\n")
            out.append_text(_found(t.remarks, "     "))
        out.append("\n")
    out.rstrip()
    return out


def _found(remarks: list[list[str]], indent: str = "") -> Text:
    out = Text()
    for about, problem, evidence in remarks:
        out.append(f"{indent}{about}: ", DIM)
        out.append(one_line(problem, 400) + "\n")
        out.append(f"{indent}    {one_line(evidence, 400)}\n", DIM)
    return out


def why_waiting(state: State, t: Task) -> str:
    if deps := state.waiting_for(t):
        return "waits for " + ", ".join(deps)
    who = t.pinned or (t.prefer if t.prefer and state.agents[t.prefer].task else None)
    if who:
        a = state.agents[who]
        return f"waits for {who}, which is {'paused' if a.paused else state.status_of(a)}"
    return "waits for a free agent" if state.present() else "waits for the first agent, open one with /add"


def tasks(state: State) -> Text:
    """Prompts with their steps and tasks first, then tasks without a prompt of their own."""
    order = [HELD, CHECKING, ACTIVE, OFFERED, QUEUED, PASSED, IN_REVIEW, DONE, CANCELLED]
    alone = [t for t in state.tasks.values() if not t.ask and (not t.job or t.kind == LESSONS) and (t.kind != LESSONS or t.status not in (DONE, CANCELLED))]
    alone.sort(key=lambda t: (order.index(t.status), int(t.id[1:]) * (-1 if t.status in (DONE, CANCELLED) else 1)))
    found, late = [], []
    for a in state.asks.values():
        one = ask_line(state, a)
        for t in workflow.tasks(state, a):
            one.append("\n  ")
            one.append_text(Text("\n  ").join(task_line(state, t).split("\n")))
        (late if workflow.over(state, a) else found).append(one)
    parts = [*found, *(task_line(state, t) for t in alone[:200]), *late[:-60:-1]]
    return Text("\n").join(parts) if parts else Text("No tasks yet. Type what you want done.", style=DIM)


def task_view(state: State, t: Task, now: float) -> Text:
    out = Text(f"{t.id}  ", "bold")
    out.append(t.status + "\n", STATE_COLOURS[t.status])
    out.append(clean(t.text) + "\n")
    if t.reply:
        out.append(f"\nReply from {t.agent or 'an agent'}\n", DIM)
        out.append(in_full(t.reply) + "\n")
    rows = [("Part of", t.ask if t.ask and len(state.asks[t.ask].tasks) > 1 else ""), ("Agent", t.agent or ""), ("Chosen", "; ".join(t.why)), ("Will change", ", ".join(t.scope)), ("Done when", "; ".join(filter(None, [t.wanted, t.done_when]))),
            ("Files", ", ".join(t.changed or t.files)), ("Waits for", ", ".join(state.waiting_for(t))), ("Built on", ", ".join(t.stack)), ("Because", t.message),
            ("Conflicts", ", ".join(t.clash)), ("Result", "" if t.reply else t.summary), ("Checks", t.result), ("Tested with", ", ".join(t.tested_with)),
            ("Verified", workflow.verdict_on(state, t)), ("Tried", t.tried), ("Now", workflow.passed_not_shown(state, t)),
            ("Issue", f"#{t.issue}" if t.issue else ""), ("Merge it", t.url or (f"git merge synapse/{t.id}" if t.status == IN_REVIEW else ""))]  # fmt: skip
    for label, value in rows:
        if value:
            out.append(f"\n{label:<12}", DIM)
            out.append(one_line(value, 400))
    if t.remarks:
        out.append("\n\nFound by others\n", DIM)
        out.append_text(_found(t.remarks))
    if t.kind == RULES and t.parts:
        out.append("\n\nLessons\n", DIM)
        out.append("\n".join(f"  {one_line(x['text'], 200)}" for x in t.parts))
    if t.notes:
        out.append("\n\nProgress\n", DIM)
        for at, _, text in t.notes[-10:]:
            out.append(f"  {clock(at)}  {one_line(text)}\n")
    out.rstrip()
    return out


def files(state: State) -> Text:
    if not state.locks and not state.claims:
        return Text("No files are locked.", style=DIM)
    out = Text()
    for lock in sorted(state.locks.values(), key=lambda x: x.path):
        out.append(f"{clean(lock.path):<40}")
        out.append(*name(state, lock.agent))
        out.append(f"  {lock.task}\n", DIM)
    for claim in state.claims.values():
        out.append(*name(state, claim.agent))
        out.append(f" waits for {clean(', '.join(claim.paths))}\n", STATE_COLOURS[WAITING])
    out.rstrip()
    return out


CHOICES = {
    "question": ("your answer", ""),
    "held": ("tries it again", "drops the task"),
    "secret": ("it is a false alarm", "it must not be saved"),
    "recovered": ("continues it as a new task", "leaves it"),
    "records": ("puts them on GitHub", "keeps them on this computer"),
    "config": ("uses them", "ignores them"),
    "plan": ("starts them", "makes one task of it, or with a reason has it planned again"),
    "findings": ("takes it as it is, marked as not verified", "sends it back, with your reason if you add one"),
}


def pull_requests(state: State) -> Text:
    ready = [t for t in state.tasks.values() if t.status == IN_REVIEW]
    later = [t for t in state.tasks.values() if t.status == PASSED]
    if not ready and not later:
        return Text("Nothing is ready to merge yet.", style=DIM)
    out = Text()
    for t in ready:
        out.append(f"{t.id:<5}", "bold")
        out.append(one_line(t.text, 80) + "\n")
        out.append(f"     {t.url or f'git merge synapse/{t.id}'}\n", STATE_COLOURS[IN_REVIEW])
        tested = t.result + (f" Tested with {', '.join(t.tested_with)}." if t.tested_with else "")
        out.append(f"     {tested}\n" if tested else "", DIM)
        if looked := workflow.verdict_on(state, t):
            out.append(f"     {looked[0].upper()}{one_line(looked[1:], 200)}\n", "" if t.verified else STATE_COLOURS[WAITING])
        for lesson in t.parts if t.kind == RULES else ():
            out.append(f"     {one_line(lesson['text'], 200)}\n")
    for t in later:
        out.append(f"{t.id:<5}", "bold")
        out.append(one_line(t.text, 80) + "\n")
        why = workflow.passed_not_shown(state, t) or (f"waits until you merge {', '.join(t.stack)}" if t.stack else "its pull request is being opened")
        out.append(f"     finished, {why}\n", DIM)
    if state.records_pr:
        out.append(f"\nThe project's records are in pull request #{state.records_pr}.\n", DIM)
    out.rstrip()
    return out


def approvals(state: State) -> Text:
    if not state.approvals:
        return Text("Nothing is waiting for you.", style=DIM)
    out = Text()
    for a in state.approvals.values():
        out.append(f"{a.number:<4}", "bold")
        out.append(*name(state, a.agent))
        out.append(f"  {a.task or a.data.get('ask', '')}\n", DIM)
        out.append("".join(f"    {line}\n" for line in in_full(a.text).splitlines()) if a.kind in ("plan", "findings") else f"    {one_line(a.text, 300)}\n")
        yes, no = CHOICES[a.kind]
        if variable := a.data.get("variable"):
            out.append(f"    /env {variable} real  or  /env {variable} test  gives it,  /deny {a.number}  goes on without it. Do not type the value here.\n", DIM)
        elif a.kind == "question":
            out.append(f"    /answer {a.number} {yes}\n", DIM)
        else:
            out.append(f"    /approve {a.number}  {yes},  /deny {a.number}  {no}\n", DIM)
    out.rstrip()
    return out


GIVES = {"real": ("agents get the real value", "#7ee787"), "test": ("agents get a test value", "#7ee787"), "nothing": ("held back", DIM)}


def environment(files: list[dict[str, Any]]) -> Text:
    out = Text()
    for f in files:
        out.append(("\n" if out else "") + clean(f["file"]) + "\n", "bold")
        if f["tracked"]:
            out.append("  This file is in git, so agents and everyone with the repository see all of it.\n", STATE_COLOURS[WAITING])
        elif not f["ignored"]:
            out.append("  git does not ignore this file, so it could be committed by accident. Add it to .gitignore.\n", STATE_COLOURS[WAITING])
        for v in f["variables"]:
            text, style = GIVES[v["give"]]
            out.append(f"  {clean(v['name']):<28}")
            out.append(text, style)
            out.append("" if v["set"] and not v["empty"] else "  (empty in your file)" if v["set"] else "  (not in your file)", DIM)
            out.append("\n")
        for name in f["missing"]:
            out.append(f"  {clean(name):<28}")
            out.append("missing: the example file names it\n", STATE_COLOURS[WAITING])
        if not f["variables"] and not f["missing"]:
            out.append("  Nothing in it yet.\n" if f["exists"] else "  There is no such file yet.\n", DIM)
    out.append("\n/env NAME real|test|nothing changes what agents get. Values are never shown here; edit them in the file or in synapse desktop.", DIM)
    return out


def answers(state: State, group: str) -> Text:
    out = Text()
    for t in state.tasks.values():
        if t.group == group:
            out.append(*name(state, t.pinned))
            out.append("  " + (one_line(t.summary, 500) if t.status == DONE else f"({t.status})") + "\n")
    out.rstrip()
    return out


def report(state: State, now: float) -> Text:
    out = Text()

    def heading(text: str) -> None:
        out.append(("\n" if out else "") + text + "\n", "bold")

    heading("Goal")
    out.append((clean(state.goal) or "None yet. Set one with /goal.") + "\n")
    if under_way := [a for a in state.asks.values() if not workflow.over(state, a)]:
        heading(f"Prompts under way ({len(under_way)})")
        for a in under_way[-25:]:
            out.append_text(ask_line(state, a))
            out.append("\n")
    groups = (("Needs you", (HELD,)), ("In progress", (ACTIVE, CHECKING, OFFERED)), ("Finished, not merged yet", (PASSED, IN_REVIEW)), ("Waiting", (QUEUED,)), ("Done", (DONE,)))
    for title, statuses in groups:
        found = [t for t in state.tasks.values() if t.status in statuses and not t.question and not t.job]
        if not found:
            continue
        heading(f"{title} ({len(found)})")
        for t in found[-25:]:
            out.append_text(task_line(state, t))
            if t.status in (ACTIVE, CHECKING) and t.notes:
                out.append(f"\n     {one_line(t.notes[-1][2])}", DIM)
            elif t.status in (PASSED, IN_REVIEW, DONE) and t.summary:
                out.append(f"\n     {one_line(t.summary)}", DIM)
            out.append("\n")
    for title, kinds in (("Decisions", ("decision",)), ("Notes and findings", ("note", "finding")), ("Ideas that were tried", ("attempt",))):
        found = [n for n in state.notes if n[2] in kinds]
        if found:
            heading(title)
            for _, who, _, text in found[-15:]:
                out.append(f"  {one_line(text, 160)}")
                out.append(f"  {who}\n", DIM)
    out.rstrip()
    return out


def clock(at: float) -> str:
    return time.strftime("%H:%M", time.localtime(at))


def describe(event: Event, s: State) -> Text | None:
    """One line for the activity list. ``s`` is the state right after the event. None: not worth a line."""
    d, out = event.data, Text()
    t = s.tasks.get(d.get("id", "")) or s.tasks.get(d.get("task") or "")
    who = d.get("code") if event.kind.startswith("agent.") else d.get("agent") or (t.agent if t else None)

    def say(*parts: str | tuple[str, str]) -> Text:
        for part in parts:
            out.append(*part) if isinstance(part, tuple) else out.append(part)
        return out

    agent, about = name(s, who), f"{t.id} {one_line(t.text, 60)}" if t else ""
    match event.kind:
        case "goal.set":
            return say(("Goal: ", "bold"), one_line(d["text"], 200)) if d["text"] else say("The goal was removed")
        case "ask.created":
            return say(("You: ", "bold"), one_line(d["text"], 200), (f"  {d['id']}", DIM)) if not d.get("unplanned", "").startswith("it looked") else None
        case "ask.planned" if d.get("why"):
            return say(f"{d['id']} starts without a plan", (f"  {d['why']}", DIM))
        case "ask.planned" if d.get("by") and d.get("done_when"):
            return say(name(s, d["by"]), f" planned {d['id']}", (f"  done when {one_line(d['done_when'], 160)}", DIM))
        case "ask.together" if d.get("score"):
            return say(f"{d['id']} scores {one_line(d['score'], 40)}", (f"  before {one_line(d['before'], 40)}" if d.get("before") else "", DIM))
        case "ask.graded":
            back = "  It goes back to its authors." if d.get("again") else ""
            return say(name(s, d["by"]), (f" grades {d['id']}: {d['grade']} of 10", "bold"), f"  {one_line(d['text'], 400)}{back}")
        case "ask.ungraded":
            return say(f"{d['id']} is not graded", (f"  {one_line(d['why'], 200)}", DIM))
        case "ask.cancelled":
            return say(f"{d['id']} was cancelled", (f"  {one_line(d.get('why', ''), 160)}", DIM))
        case "task.verified":
            return say(name(s, d["by"]), (f" verified {t.id}", STATE_COLOURS[DONE]), f"  {one_line(d['text'], 400)}")
        case "task.unverified":
            return say((f"{t.id} is not verified", "bold"), f"  {one_line(d['why'], 200)}")
        case "task.written":
            return say(("New lessons for you to decide about: ", "bold"), f"{t.id}  ", " / ".join(one_line(x["text"], 200) for x in d["words"]))
        case "job.finding":
            return say(agent, f" found a problem in {d['found'][0]}: ", one_line(d["found"][1], 300))
        case "task.created" if t.job or t.kind == RULES:
            return None
        case "task.created" if t.ask:
            if t.question:
                return None  # the answer follows at once
            alone = d["text"] == s.asks[t.ask].text
            return say((f"{t.id} ", "bold"), "" if alone else one_line(d["text"], 200), (f"{'is all of' if alone else '  part of'} {t.ask}", DIM))
        case "task.created":
            group = d.get("group")
            return None if group and d["id"][1:] != group[1:] else say(("You: ", "bold"), one_line(d["text"], 200), ("  " + ("to everyone" if group else d["id"]), DIM))
        case "task.offered" if t.job:
            return None
        case "task.accepted" if t.job:
            return say(agent, f" {JOB[t.kind][1]} {t.about or 'lessons'}")
        case "task.queued" if t.job:
            return say(f"Somebody else has to {JOB[t.kind][0]} {t.about or 'lessons'}", (f"  {one_line(d.get('why', ''), 160)}", DIM))
        case "task.done" | "task.cancelled" | "task.held" if t.job:
            return None  # what came of it follows in a line of its own
        case "task.accepted" if t.question:
            return None
        case "task.offered":
            return say(agent, f" gets {about}", ("  because " + "; ".join(d["why"]), DIM))
        case "task.accepted":
            return say(agent, f" started {t.id}", (f"  done when {one_line(d['done_when'], 80)}" if d["done_when"] else "", DIM))
        case "task.progress":
            return say(agent, f"  {one_line(d['text'], 160)}")
        case "task.checking":
            return say(agent, f" finished {t.id}, checking it now")
        case "task.returned":
            return say((f"{t.id} goes back to ", STATE_COLOURS[WAITING]), agent, (f"  {one_line(d['why'], 160)}", DIM))
        case "task.passed":
            return say((f"{t.id} passed all checks", STATE_COLOURS[DONE]))
        case "task.in_review":
            return say(f"{t.id} is ready for you to merge", (f"  {t.url or f'git merge synapse/{t.id}'}" if t.pushed else "", DIM))
        case "task.updated":
            return say(f"{t.id} was brought up to date and passed again")
        case "task.takein" if d["takein"]:
            return say(agent, f" gets the newest version of {', '.join(d['takein'])}")
        case "needs_you":
            return say(("Needs you (/approvals): ", STATE_COLOURS[WAITING]), one_line(d["text"], 300))
        case "agent.permission" if d["what"]:
            return say(agent, (" waits for your permission in its window: ", STATE_COLOURS[WAITING]), one_line(d["what"], 160))
        case "records.saved":
            return say(f"The project's records are in pull request #{d['pr']}")
        case "main.moved" if s.seq > 40:
            return say(("The main branch has new commits", DIM))
        case "agent.restarting":
            return say(agent, " starts again with an empty conversation")
        case "task.done":
            if t.reply and t.kind != RULES:
                return say(("Reply from ", "bold"), agent, (f"  {t.id}\n", DIM), in_full(t.reply))
            return say((f"{t.id} is done", STATE_COLOURS[DONE]))
        case "task.queued":
            why = d.get("why", "").split("\n")[0].rstrip(":")
            return say(f"{t.id} goes back to ", name(s, d["prefer"]), (f"  {one_line(why, 160)}", DIM)) if d.get("prefer") else say(f"{t.id} is back in the queue", (f"  {one_line(why, 160)}", DIM))
        case "task.missed":
            return say(agent, f" did not accept {t.id}")
        case "task.held":
            return say((f"{t.id} is on hold", STATE_COLOURS[HELD]), f"  {one_line(d['why'], 200)}")
        case "task.cancelled":
            return say(f"{t.id} was cancelled", (f"  {one_line(d.get('why', ''), 160)}", DIM))
        case "lock.waiting":
            return say(agent, " waits for ", clean(", ".join(d["paths"])))
        case "question.asked":
            how = "/approvals" if d.get("variable") else f"/answer {s.agents[who].question}"
            return say(agent, (f" asks ({how}): ", STATE_COLOURS[WAITING]), one_line(d["text"], 300))
        case "question.answered":
            return say(("You answered: ", "bold"), one_line(d["text"], 200))
        case "note.saved":
            return say((f"{d['kind'].capitalize()} from {d['who']}: ", "bold"), one_line(d["text"], 200))
        case "message.sent" if d["from"] != "synapse":
            return say(name(s, d["from"]), " to ", name(s, d["to"]), f": {one_line(d['text'].split(': ', 1)[-1], 200)}")
        case "agent.joined":
            return say(agent, " joined" if d["session"] else " is being opened")
        case "agent.effort":
            return say(agent, f" gets effort {d['level'] or 'as its CLI sets it'} from its next task")
        case "agent.level" if d.get("restart"):
            return say(agent, f" starts again with effort {d['level'] or 'as its CLI sets it'} for {d['task']}, in the same conversation")
        case "agent.level":
            return say(agent, f" goes on with effort {d['level'] or 'as its CLI sets it'}")
        case "agent.reopened":
            return say(agent, " is back")
        case "agent.closed":
            if d.get("lost"):
                return say(agent, (" stopped, because its window was closed", STATE_COLOURS[WAITING]), f". Nothing is lost. /resume {who[-4:]} opens it again")
            return say(agent, " closed") if not s.agents[who].stopped else None
        case "agent.left":
            return None
        case "agent.stopped":
            return say(agent, " was stopped" if not d.get("why") else " stopped")
        case "agent.resumed":
            return say(agent, " continues")
        case "agent.paused":
            return say(agent, " is paused after its current task")
        case "agent.role":
            return say(agent, f" is now responsible for: {one_line(d['role'], 120)}")
        case "agent.removed":
            return say(agent, " was removed")
        case "setting.changed":
            return say(f"Setting {d['name']} is now {one_line(d['value'], 80) or 'empty'}")
        case "notice":
            return say((one_line(d["text"], 300), STATE_COLOURS[WAITING]))
        case "synapse.shut_down":
            return say("Synapse shut down")
    return None


def mentions(event: Event, state: State, what: str) -> bool:
    """Does this event belong to the history of an agent, a task or a date (2026-12-22)?"""
    if re.fullmatch(r"\d{4}-\d\d-\d\d", what):
        return time.strftime("%Y-%m-%d", time.localtime(event.ts)) == what
    d = event.data
    values: Iterable[str | None] = (d.get("id"), d.get("task"), d.get("code") if event.kind.startswith("agent.") else None, d.get("agent"), d.get("from"), d.get("to"))
    task = state.tasks.get(d.get("id", "")) or state.tasks.get(d.get("task") or "")
    return what in values or bool(task and (task.agent == what and event.kind.startswith("task.") or what in (task.ask, task.about)))
