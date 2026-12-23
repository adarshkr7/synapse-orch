"""Project state, computed only from events.

``State.apply`` reads no clock, no random numbers and no files. The background
process, the terminal interface and a replay after a crash all run this same
function, which is why they always agree.
"""

from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, field
from typing import Any

from synapse.core import paths
from synapse.core.log import Event, canonical

# Task states
QUEUED, OFFERED, ACTIVE, CHECKING, PASSED, IN_REVIEW, DONE, HELD, CANCELLED = (
    "queued", "offered", "active", "checking", "passed", "in review", "done", "held", "cancelled",
)  # fmt: skip
CHECKED = frozenset({PASSED, IN_REVIEW})  # finished, but not merged yet
OVER = frozenset({DONE, CANCELLED})
ASSIGNED = frozenset({OFFERED, ACTIVE, CHECKING})  # belongs to an agent right now

# Agent states
IDLE, WORKING, WAITING, WITH_YOU, STOPPED, CLOSED = "idle", "working", "waiting", "with you", "stopped", "closed"

# What agents do besides writing. Such a job never changes the project.
PLAN, VERIFY, JUDGE, LESSONS = "plan", "verify", "judge", "lessons"
JOBS = frozenset({PLAN, VERIFY, JUDGE, LESSONS})
RULES = "rules"  # the change that puts lessons into AGENTS.md and CLAUDE.md. Synapse writes it, not an agent

PRIORITIES = ("low", "normal", "high", "urgent")
MISTAKES_KEPT = 40
NOTES_KEPT = 30
DEPTH = 3  # at most this many unmerged tasks below one task
RESOURCE = "resource:"  # locks on shared things that are not files
MAIN = "main"  # in Task.takein: the newest version of the main branch


@dataclass(slots=True)
class Agent:
    code: str
    cli: str
    model: str
    session: str
    computer: str = ""
    pid: int = 0  # the process to watch
    born: float = 0.0  # when that process started, because a number is used again after a restart
    simulated: bool = False
    opened_by_synapse: bool = False
    joined_at: float = 0.0
    role: str = ""
    stopped: bool = False
    stopping: bool = False  # stopped, but its session has not confirmed yet
    paused: bool = False
    closed: bool = False
    lost: bool = False  # closed, and neither you nor Synapse had asked for it
    with_you: bool = False
    takeover: bool = False  # you keep control until you type "synapse resume"
    permission: str = ""  # what its CLI is asking you in its own window
    removed: bool = False
    opening: bool = False  # its session is expected (again)
    fresh: bool = False  # /restart: close it, then begin an empty conversation
    task: str | None = None
    question: int | None = None  # the open question it is waiting on
    misses: int = 0  # offers in a row that it did not accept
    note: str = ""
    note_at: float = 0.0
    done: int = 0
    history: list[str] = field(default_factory=list)  # recent task ids, newest last
    touched: list[str] = field(default_factory=list)  # recent files, newest last
    workspace: str = ""  # its own copy of the project
    levels: list[str] = field(default_factory=list)  # the levels of effort that its model has
    effort: str = ""  # the one you chose for it. Empty: whatever its CLI does by itself
    level: str = ""  # the one its CLI was told, which a step of the workflow can change
    runs: str = ""  # the one its CLI says it uses, if it says so
    unsaved: str | None = None  # a task that left it, whose newest work may exist only in the workspace
    blocked: int | None = None  # the workspace cannot be used until you decide about this approval
    aside: bool = False  # you decided: leave the files with the possible secret out
    stale: list[str] = field(default_factory=list)  # files that changed since it last read them


@dataclass(slots=True)
class Task:
    id: str
    text: str
    created_at: float
    priority: str = "normal"
    question: bool = False  # answered with text; nobody edits files
    group: str = ""  # questions asked together with @all
    deps: list[str] = field(default_factory=list)
    pinned: str | None = None  # only this agent may do it
    prefer: str | None = None  # sent back: this agent first, while it is available
    status: str = QUEUED
    agent: str | None = None  # who has it now, or had it last
    why: list[str] = field(default_factory=list)
    attempt: int = 0
    code: str = ""  # one-time code of the current offer
    scope: list[str] = field(default_factory=list)  # files the agent expects to change
    done_when: str = ""
    files: list[str] = field(default_factory=list)  # files it has locked, in any attempt
    started_at: float | None = None
    ended_at: float | None = None
    rounds: int = 0  # times it was sent back
    reminders: int = 0
    message: str = ""  # why it was sent back or is held
    held_for: str = ""  # stopped, stuck, failed, broken, approval, cancelled
    summary: str = ""
    notes: list[list[Any]] = field(default_factory=list)  # [time, agent, text]
    issue: int = 0  # the GitHub issue it came from
    # The work itself. Commits are named by their hash; the core never looks inside them.
    prepared: int = 0  # the attempt for which the workspace is ready
    base: str = ""  # its own work starts after this commit
    saved: str = ""  # the newest save
    head: str = ""  # the commit that passed every check
    pushed: str = ""  # the commit that you can merge
    changed: list[str] = field(default_factory=list)  # files that its own commits change
    stack: list[str] = field(default_factory=list)  # tasks it is built on
    has: dict[str, str] = field(default_factory=dict)  # task -> the version of it that is included
    takein: list[str] = field(default_factory=list)  # to merge into the workspace: task ids or MAIN
    clash: list[str] = field(default_factory=list)  # files with conflict marks for the agent to resolve
    rebuild: bool = False  # something it was built on is gone
    recheck: bool = False
    result: str = ""  # what the checks found, in words
    tested_with: list[str] = field(default_factory=list)
    sent: list[str] = field(default_factory=list)  # commits that GitHub already sent back once
    pr: int = 0
    url: str = ""
    tidy: bool = False  # it is over, but its branches or pull request still need attention
    recover: bool = False  # you merged or closed it while newer work existed
    # The workflow, ARCHITECTURE.md section 9.
    kind: str = ""  # empty for ordinary work, otherwise one of JOBS, or RULES
    ask: str = ""  # the prompt it belongs to
    wanted: str = ""  # what counts as done, according to the plan
    workers: list[str] = field(default_factory=list)  # everyone who has worked on it, so none of them can verify it
    looks: int = 0  # times that a verifier sent it back
    verified: str = ""  # by whom
    verified_at: str = ""  # the commit that was looked at
    tried: str = ""  # what the verifier says it did
    remarks: list[list[str]] = field(default_factory=list)  # [about, problem, evidence]: open points
    unverified: str = ""  # why nobody verified it
    unchanged: bool = False  # it ended without a changed file, so its summary is the result
    retell: bool = False  # its pull request says something that is out of date
    # Only for jobs
    about: str = ""  # the task or ask that it is about
    commit: str = ""  # exactly this version
    without: list[str] = field(default_factory=list)  # agents that gave up on it
    parts: list[dict[str, Any]] = field(default_factory=list)  # what it has answered so far

    @property
    def job(self) -> bool:
        return self.kind in JOBS

    @property
    def edits(self) -> bool:
        """May whoever has it change files?"""
        return not self.question and not self.kind

    @property
    def reply(self) -> str:
        """Nothing was changed, so what the agent wrote is what you get."""
        return self.summary if self.status == DONE and not self.kind and (self.question or self.unchanged) else ""

    @property
    def title(self) -> str:
        line = " ".join(self.text.split("\n", 1)[0].split())
        return line if len(line) <= 70 else line[:69].rstrip() + "…"


@dataclass(slots=True)
class Ask:
    """One prompt of yours, and everything that is done for it."""

    id: str
    text: str
    created_at: float
    priority: str = "normal"
    issue: int = 0
    deps: list[str] = field(default_factory=list)
    tasks: list[str] = field(default_factory=list)
    planned_by: str = ""
    unplanned: str = ""  # why there was no planner
    done_when: str = ""  # for the whole of it
    parts: list[dict[str, Any]] = field(default_factory=list)  # a plan that waits for your yes
    commit: str = ""  # all of its work in one commit
    base: str = ""  # main, without it
    score: str = ""  # what your score command said about that commit
    score_before: str = ""  # and about main without it
    grade: int | None = None
    graded_by: str = ""
    fulfilled: bool = False
    verdict: str = ""  # the judge's words
    remarks: list[list[str]] = field(default_factory=list)  # [about, problem, evidence]
    ungraded: str = ""  # why there is no grade
    sent_back: int = 0  # times that a judge sent it back
    changed: list[str] = field(default_factory=list)  # tasks that were changed after the grade
    cancelled: bool = False

    @property
    def title(self) -> str:
        line = " ".join(self.text.split("\n", 1)[0].split())
        return line if len(line) <= 70 else line[:69].rstrip() + "…"


@dataclass(slots=True)
class Lock:
    path: str
    agent: str
    task: str
    number: int
    since: float


@dataclass(slots=True)
class Claim:
    """An agent waiting for files that somebody else holds."""

    agent: str
    task: str
    paths: list[str]
    seq: int
    since: float


@dataclass(slots=True)
class Approval:
    number: int
    kind: str  # question, held, secret, recovered, records, config, plan or findings
    text: str
    agent: str | None
    task: str | None
    at: float
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class State:
    seq: int = 0
    ts: float = 0.0
    goal: str = ""
    goals: list[str] = field(default_factory=list)
    shut_down: bool = False
    agents: dict[str, Agent] = field(default_factory=dict)
    tasks: dict[str, Task] = field(default_factory=dict)
    locks: dict[str, Lock] = field(default_factory=dict)  # path key -> lock
    claims: dict[str, Claim] = field(default_factory=dict)  # agent -> its one waiting claim
    approvals: dict[int, Approval] = field(default_factory=dict)
    inbox: dict[str, list[list[Any]]] = field(default_factory=dict)  # agent -> [wakes it, text], not delivered yet
    settings: dict[str, str] = field(default_factory=dict)
    notes: list[list[Any]] = field(default_factory=list)  # [time, who, kind, text]
    allowed: list[str] = field(default_factory=list)  # what you approved, by fingerprint
    main: str = ""  # the newest main that Synapse has seen
    records_pr: int = 0
    asks: dict[str, Ask] = field(default_factory=dict)
    mistakes: list[list[Any]] = field(default_factory=list)  # [time, task, who noticed it, text], not learned from yet
    lessons: list[str] = field(default_factory=list)  # in the marked section of main, when last read
    learned: list[dict[str, str]] = field(default_factory=list)  # new ones that you have not merged yet
    refused: list[str] = field(default_factory=list)  # lessons that you did not want
    next_task: int = 1
    next_ask: int = 1
    next_job: int = 1
    next_lock: int = 1
    next_approval: int = 1

    # ---- reading -------------------------------------------------------------

    def present(self) -> list[Agent]:
        return [a for a in self.agents.values() if not a.removed]

    def status_of(self, agent: Agent) -> str:
        if agent.stopped:
            return STOPPED
        if agent.closed:
            return CLOSED
        if agent.with_you:
            return WITH_YOU
        if agent.code in self.claims or agent.question or agent.permission or (agent.task and self.tasks[agent.task].status == CHECKING):
            return WAITING
        return WORKING if agent.task and self.tasks[agent.task].status == ACTIVE else IDLE

    def ready(self, task: Task) -> bool:
        return task.status == QUEUED and task.kind != RULES and not self.waiting_for(task) and not any(a.unsaved == task.id for a in self.agents.values())

    def waiting_for(self, task: Task) -> list[str]:
        late = [d for d in task.deps if not self.finished(self.tasks[d])]
        below = self.below(task, task.deps)
        return late or (sorted(below) if len(below) > DEPTH else [])

    def finished(self, task: Task) -> bool:
        """Good enough for others to build on."""
        return task.status == DONE or self.current(task)

    def current(self, task: Task) -> bool:
        """Checked, not merged yet, and still containing the newest version of everything it is built on."""
        return task.status in CHECKED and all(
            self.tasks[o].status == DONE or (self.current(self.tasks[o]) and task.has.get(o) == self.tasks[o].head) for o in task.stack
        )

    def below(self, task: Task, also: list[str] | tuple[str, ...] = ()) -> set[str]:
        """Every unmerged task that this one is built on, directly or through others."""
        found: set[str] = set()
        todo = [*task.stack, *also]
        while todo:
            other = self.tasks[todo.pop()]
            if other.id not in found and other.status not in OVER:
                found.add(other.id)
                todo.extend(other.stack)
        return found

    def newer(self, task: Task, files: list[str]) -> list[str]:
        """Finished, unmerged work on these files that this task does not contain yet."""
        wanted, have = {paths.key(f) for f in files}, self.below(task)
        return [
            o.id for o in self.tasks.values()
            if o.id != task.id and o.id not in have and o.kind != RULES and self.current(o)
            and task.id not in self.below(o) and wanted & {paths.key(f) for f in o.changed}
        ]  # fmt: skip

    def outdated(self, task: Task) -> bool:
        """Finished work that must be brought up to date, now that everything below it has settled."""
        below = [self.tasks[o] for o in task.stack]
        return (
            task.status in CHECKED
            and all(o.status in OVER or self.current(o) for o in below)
            and (task.recheck or any(o.status in OVER or task.has.get(o.id) != o.head for o in below))
        )

    def locks_of(self, task_id: str) -> list[Lock]:
        return [lock for lock in self.locks.values() if lock.task == task_id]

    def digest(self) -> str:
        """A fingerprint of the whole state. Two copies agree exactly when these match."""
        return hashlib.sha256(canonical(asdict(self)).encode()).hexdigest()

    # ---- writing: only through events -----------------------------------------

    def apply(self, event: Event) -> None:
        if event.seq != self.seq + 1:
            raise ValueError(f"expected event {self.seq + 1}, got {event.seq}")
        handler = _HANDLERS.get(event.kind)
        if handler is None:
            raise ValueError(f"event {event.seq} has the unknown kind {event.kind!r}; this log needs a newer Synapse")
        handler(self, event.ts, event.data)
        self.seq, self.ts = event.seq, event.ts

    def _leave_agent(self, task: Task) -> None:
        """The task no longer belongs to its agent: free its locks and forget what it was waiting for."""
        for k in [k for k, lock in self.locks.items() if lock.task == task.id]:
            del self.locks[k]
        agent = self.agents.get(task.agent or "")
        if agent and agent.task == task.id:
            agent.task = None
            if agent.workspace and task.edits:
                agent.unsaved = task.id
            self.claims.pop(agent.code, None)
            self._drop_question(agent)
        if task.status in ASSIGNED:
            task.attempt += 1  # anything the old agent still sends is out of date
        task.code = ""

    def _drop_question(self, agent: Agent) -> None:
        if agent.question:
            self.approvals.pop(agent.question, None)
            agent.question = None

    def _ask_you(self, kind: str, text: str, agent: str | None, task: str | None, ts: float, data: dict[str, Any] | None = None) -> int:
        number = self.next_approval
        self.approvals[number] = Approval(number, kind, text, agent, task, ts, data or {})
        self.next_approval += 1
        return number

    def _settle_held(self, task: Task, *also: str) -> None:
        blocked = {a.blocked for a in self.agents.values()}
        for n in [n for n, a in self.approvals.items() if a.kind in ("held", "findings", *also) and a.task == task.id and n not in blocked]:
            del self.approvals[n]

    def _reopened(self, task: Task) -> None:
        """Finished work is being changed again, so what others said about it no longer holds."""
        ask = self.asks.get(task.ask)
        task.verified = task.verified_at = task.tried = task.unverified = ""
        if not ask:
            return
        if ask.grade is None:
            ask.commit = ask.ungraded = ""
        elif task.id not in ask.changed:
            ask.changed.append(task.id)

    def _mistake(self, ts: float, task: str, d: dict) -> None:
        if found := d.get("mistake"):
            self.mistakes.append([ts, task, *found])
            del self.mistakes[:-MISTAKES_KEPT]


def _recent(items: list[str], value: str, limit: int) -> None:
    if value in items:
        items.remove(value)
    items.append(value)
    del items[:-limit]


# ---- Synapse itself -----------------------------------------------------------


def _on_started(s: State, ts: float, d: dict) -> None:
    s.shut_down = False


def _on_shut_down(s: State, ts: float, d: dict) -> None:
    s.shut_down = True


def _on_goal(s: State, ts: float, d: dict) -> None:
    if s.goal:
        s.goals.append(s.goal)
    s.goal = d["text"]


def _on_setting(s: State, ts: float, d: dict) -> None:
    s.settings[d["name"]] = d["value"]


def _on_note(s: State, ts: float, d: dict) -> None:
    s.notes.append([ts, d["who"], d["kind"], d["text"]])


def _on_notice(s: State, ts: float, d: dict) -> None:
    pass  # something you should see; it changes nothing


# ---- agents -------------------------------------------------------------------


def _on_agent_joined(s: State, ts: float, d: dict) -> None:
    s.agents[d["code"]] = Agent(
        code=d["code"], cli=d["cli"], model=d["model"], session=d["session"], computer=d.get("computer", ""),
        simulated=d.get("simulated", False), opened_by_synapse=d.get("opened", False), role=d.get("role", ""), joined_at=ts,
        pid=d.get("pid", 0), born=d.get("born", 0.0), opening=not d["session"],
        levels=list(d.get("levels", [])), effort=d.get("effort", ""), level=d.get("effort", ""),
    )  # fmt: skip


def _on_agent_reopened(s: State, ts: float, d: dict) -> None:
    agent = s.agents[d["code"]]
    agent.session, agent.closed, agent.opening, agent.lost = d["session"], False, False, False
    agent.pid, agent.born = d.get("pid", 0), d.get("born", 0.0)
    agent.role = d.get("role") or agent.role
    agent.model = agent.model or d.get("model", "")  # not every CLI says which model it uses before it runs
    agent.levels = list(d.get("levels") or agent.levels)
    if not agent.opened_by_synapse:  # you started it again, in your own way
        agent.level = d.get("effort", "")


def _on_agent_effort(s: State, ts: float, d: dict) -> None:
    s.agents[d["code"]].effort = d["level"]


def _on_agent_level(s: State, ts: float, d: dict) -> None:
    """The CLI is told another level. ``restart``: it has to start again for that, in the same conversation."""
    agent = s.agents[d["code"]]
    agent.level, agent.runs = d["level"], ""
    if d.get("restart"):
        agent.closed, agent.opening, agent.permission = True, True, ""


def _on_agent_runs(s: State, ts: float, d: dict) -> None:
    s.agents[d["code"]].runs = d["level"]


def _on_agent_window(s: State, ts: float, d: dict) -> None:
    agent = s.agents[d["code"]]
    agent.pid, agent.born = d["pid"], d["born"]


def _on_agent_workspace(s: State, ts: float, d: dict) -> None:
    s.agents[d["code"]].workspace = d["path"]


def _on_agent_restarting(s: State, ts: float, d: dict) -> None:
    s.agents[d["code"]].fresh = True


def _on_agent_stale(s: State, ts: float, d: dict) -> None:
    agent = s.agents[d["code"]]
    agent.stale = list(dict.fromkeys([*agent.stale, *d["files"]]))


def _on_agent_seen(s: State, ts: float, d: dict) -> None:
    agent, seen = s.agents[d["code"]], set(d["files"])
    agent.stale = [f for f in agent.stale if f not in seen]


def _on_agent_permission(s: State, ts: float, d: dict) -> None:
    s.agents[d["code"]].permission = d["what"]


def _on_agent_closed(s: State, ts: float, d: dict) -> None:
    agent = s.agents[d["code"]]
    agent.closed, agent.stopping, agent.with_you, agent.opening = True, False, False, False
    agent.takeover, agent.permission, agent.lost = False, "", bool(d.get("lost"))
    if agent.fresh:  # a new conversation has not read anything yet
        agent.fresh, agent.opening, agent.session, agent.stale = False, True, "", []
        agent.level, agent.runs = agent.effort, ""


def _on_agent_stopped(s: State, ts: float, d: dict) -> None:
    agent = s.agents[d["code"]]
    agent.stopped, agent.stopping, agent.with_you, agent.opening = True, not agent.closed, False, False
    agent.takeover, agent.fresh, agent.lost = False, False, False


def _on_agent_halted(s: State, ts: float, d: dict) -> None:
    s.agents[d["code"]].stopping = False


def _on_agent_resumed(s: State, ts: float, d: dict) -> None:
    agent = s.agents[d["code"]]
    agent.stopped, agent.stopping, agent.paused, agent.misses, agent.lost = False, False, False, 0, False
    if agent.closed and not agent.opening:
        agent.opening, agent.level, agent.runs = True, agent.effort, ""


def _on_agent_left(s: State, ts: float, d: dict) -> None:
    """You know that it is closed, and it can stay that way."""
    s.agents[d["code"]].lost = False


def _on_agent_paused(s: State, ts: float, d: dict) -> None:
    s.agents[d["code"]].paused = True


def _on_agent_with_you(s: State, ts: float, d: dict) -> None:
    agent = s.agents[d["code"]]
    agent.with_you, agent.takeover = d["on"], d.get("takeover", False)


def _on_agent_role(s: State, ts: float, d: dict) -> None:
    s.agents[d["code"]].role = d["role"]


def _on_agent_removed(s: State, ts: float, d: dict) -> None:
    agent = s.agents[d["code"]]
    agent.removed, agent.stopping, agent.with_you = True, False, False
    s.inbox.pop(agent.code, None)



def _on_message_sent(s: State, ts: float, d: dict) -> None:
    s.inbox.setdefault(d["to"], []).append([d.get("wake", False), d["text"]])


def _on_messages_read(s: State, ts: float, d: dict) -> None:
    left = s.inbox.pop(d["agent"], [])[d["count"] :]
    if left:
        s.inbox[d["agent"]] = left


# ---- tasks --------------------------------------------------------------------


def _on_task_created(s: State, ts: float, d: dict) -> None:
    s.tasks[d["id"]] = Task(
        id=d["id"], text=d["text"], created_at=ts, priority=d.get("priority", "normal"), question=d.get("question", False),
        group=d.get("group", ""), deps=list(d.get("deps", [])), pinned=d.get("pinned"),
    )  # fmt: skip
    task = s.tasks[d["id"]]
    task.issue = d.get("issue", 0)
    for name in ("kind", "ask", "wanted", "about", "commit", "prefer", "message"):
        if name in d:
            setattr(task, name, d[name])
    if older := d.get("continues"):  # newer work on a task that you merged or closed meanwhile
        before = s.tasks[older]
        task.saved, task.base, task.stack, task.has = before.saved, before.head, [older], {older: before.head}
        task.files = list(before.files)
    if d["id"].startswith("J"):
        s.next_job = max(s.next_job, int(d["id"][1:]) + 1)
        return
    s.next_task = max(s.next_task, int(d["id"][1:]) + 1)
    if task.ask and task.id not in s.asks[task.ask].tasks:
        s.asks[task.ask].tasks.append(task.id)


def _on_task_changed(s: State, ts: float, d: dict) -> None:
    task = s.tasks[d["id"]]
    for name in ("priority", "pinned", "deps", "recheck", "rebuild", "unverified", "question", "ask", "remarks"):
        if name in d:
            setattr(task, name, d[name])
    if "ask" in d:  # a question that turned out to be work
        s.asks[task.ask].tasks.append(task.id)
        if task.status == ACTIVE:
            _add(task.workers, task.agent)


def _add(items: list[str], value: str | None) -> None:
    if value and value not in items:
        items.append(value)


def _on_task_offered(s: State, ts: float, d: dict) -> None:
    task, agent = s.tasks[d["id"]], s.agents[d["agent"]]
    task.status, task.agent, task.why, task.code = OFFERED, agent.code, list(d["why"]), d["code"]
    task.attempt += 1
    task.takein = _joined(task.takein, d.get("takein", []))
    if task.job:
        task.parts, task.remarks = [], []  # whoever gets it starts over
    agent.task = task.id


def _joined(a: list[str], b: list[str]) -> list[str]:
    return list(dict.fromkeys([*a, *b]))


def _on_task_prepared(s: State, ts: float, d: dict) -> None:
    """The workspace holds this task now, with everything it needed merged in."""
    task = s.tasks[d["id"]]
    task.prepared, task.takein, task.rebuild, task.clash = task.attempt, [], False, d.get("clash", [])
    if task.job:
        s.lessons = list(d.get("lessons", s.lessons))
    else:
        _set_work(task, d)


def _on_task_takein(s: State, ts: float, d: dict) -> None:
    task = s.tasks[d["id"]]
    task.takein = _joined(task.takein, d["takein"])


def _on_task_merged_in(s: State, ts: float, d: dict) -> None:
    task = s.tasks[d["id"]]
    task.takein = [x for x in task.takein if x not in d["takein"]]
    task.clash = _joined(task.clash, d.get("clash", []))
    _set_work(task, d)


def _set_work(task: Task, d: dict) -> None:
    for name in ("base", "saved", "head", "stack", "has", "result", "tested_with", "changed"):
        if name in d:
            setattr(task, name, d[name])


def _on_task_saved(s: State, ts: float, d: dict) -> None:
    task, agent = s.tasks[d["id"]], s.agents[d["agent"]]
    if d.get("head"):
        task.saved = d["head"]
    if d.get("left") and agent.unsaved == task.id:
        agent.unsaved, agent.aside, agent.blocked = None, False, None


def _on_task_updated(s: State, ts: float, d: dict) -> None:
    """Finished work took in newer versions of what it is built on, and passed again."""
    task = s.tasks[d["id"]]
    _set_work(task, d)
    task.saved, task.recheck = task.head, False
    if d.get("outside"):  # someone else's changes, which nobody has verified
        if task.ask:
            s._reopened(task)
            task.unverified = d["outside"]
    if "words" in d:
        task.parts = d["words"]


def _on_task_tidied(s: State, ts: float, d: dict) -> None:
    s.tasks[d["id"]].tidy = False


def _on_task_recovered(s: State, ts: float, d: dict) -> None:
    task = s.tasks[d["id"]]
    task.recover = False
    if d.get("why"):
        s._ask_you("recovered", d["why"], task.agent, task.id, ts)


def _on_task_missed(s: State, ts: float, d: dict) -> None:
    task = s.tasks[d["id"]]
    agent = s.agents[task.agent]
    s._leave_agent(task)
    task.status, agent.misses = QUEUED, agent.misses + 1


def _on_task_accepted(s: State, ts: float, d: dict) -> None:
    task = s.tasks[d["id"]]
    agent = s.agents[task.agent]
    task.status, task.scope, task.done_when = ACTIVE, list(d["files"]), d["done_when"]
    task.started_at = task.started_at or ts
    task.reminders, agent.misses, agent.note, agent.note_at = 0, 0, "", ts
    if task.edits:
        _add(task.workers, agent.code)
    if not task.job:
        _recent(agent.history, task.id, 12)


def _on_task_progress(s: State, ts: float, d: dict) -> None:
    task = s.tasks[d["id"]]
    agent = s.agents[task.agent]
    task.notes.append([ts, agent.code, d["text"]])
    del task.notes[:-NOTES_KEPT]
    agent.note, agent.note_at = d["text"], ts


def _on_task_reminded(s: State, ts: float, d: dict) -> None:
    s.tasks[d["id"]].reminders += 1


def _on_task_checking(s: State, ts: float, d: dict) -> None:
    task = s.tasks[d["id"]]
    agent = s.agents[task.agent]
    task.status, task.summary, task.code = CHECKING, d["summary"], ""
    s.claims.pop(agent.code, None)
    s._drop_question(agent)


def _on_task_returned(s: State, ts: float, d: dict) -> None:
    """A check failed. The agent keeps the task and its locks, and gets a new attempt straight away."""
    task = s.tasks[d["id"]]
    task.status, task.message, task.code = OFFERED, d["why"], d["code"]
    task.attempt, task.rounds = task.attempt + 1, task.rounds + 1
    task.takein = _joined(task.takein, d.get("takein", []))
    s._mistake(ts, task.id, d)


def _on_task_passed(s: State, ts: float, d: dict) -> None:
    task = s.tasks[d["id"]]
    agent = s.agents[task.agent]
    s._leave_agent(task)
    s._settle_held(task, "secret")
    task.status, task.message, task.ended_at, task.clash, task.recheck = PASSED, "", ts, [], False
    task.verified = task.verified_at = task.tried = task.unverified = ""
    _set_work(task, d)
    task.saved, agent.unsaved = task.head, None
    agent.done += 1


def _on_task_in_review(s: State, ts: float, d: dict) -> None:
    task = s.tasks[d["id"]]
    task.status, task.pushed, task.retell = IN_REVIEW, d.get("head", ""), False
    task.pr, task.url = d.get("pr", 0), d.get("url", "")


def _on_task_done(s: State, ts: float, d: dict) -> None:
    task = s.tasks[d["id"]]
    if task.status in ASSIGNED and not task.job:
        s.agents[task.agent].done += 1
    s._settle_held(task, "secret")
    _over(s, task)
    task.unchanged = d.get("unchanged", False)
    task.recover = task.recover and not task.unchanged
    task.status, task.message, task.ended_at = DONE, "", ts
    task.summary = d.get("summary", task.summary)
    if not task.agent and d.get("agent"):  # its planner knew the answer
        task.agent = d["agent"]
        _recent(s.agents[task.agent].history, task.id, 12)
    if task.kind == RULES:
        done = {x["text"] for x in task.parts}
        s.learned = [x for x in s.learned if x["text"] not in done]


def _over(s: State, task: Task) -> None:
    newer = task.status not in CHECKED and task.status != DONE and bool(task.head)
    s._leave_agent(task)
    task.tidy, task.recover = bool(task.saved or task.pr), newer


def _on_task_queued(s: State, ts: float, d: dict) -> None:
    """Back in the queue: from Held, or because its agent is gone, reassigned or gave way."""
    task = s.tasks[d["id"]]
    if task.status in CHECKED:
        s._reopened(task)
    s._settle_held(task)
    if d.get("without"):
        _add(task.without, task.agent)
    s._leave_agent(task)
    s._mistake(ts, task.id, d)
    task.status, task.message, task.held_for, task.ended_at = QUEUED, d.get("why", ""), "", None
    task.remarks = d.get("remarks", [] if d.get("again") else task.remarks)
    task.looks = 0 if d.get("again") else task.looks + bool(d.get("looked"))
    task.takein, task.rebuild, task.recheck = _joined(task.takein, d.get("takein", [])), task.rebuild or d.get("rebuild", False), False
    if d.get("commit"):
        task.sent.append(d["commit"])
    task.prefer = d.get("prefer", task.prefer if task.job else None)
    task.rounds = 0 if d.get("again") else task.rounds + (1 if d.get("counts") else 0)
    if d.get("pinned"):
        task.pinned = d["pinned"]
    for other in d.get("after", []):
        if other not in task.deps:
            task.deps.append(other)


def _on_task_held(s: State, ts: float, d: dict) -> None:
    task = s.tasks[d["id"]]
    if task.status in CHECKED:
        s._reopened(task)
    s._settle_held(task)
    agent = task.agent
    s._leave_agent(task)
    s._mistake(ts, task.id, d)
    task.status, task.message, task.held_for = HELD, d["why"], d["reason"]
    task.takein, task.rebuild = _joined(task.takein, d.get("takein", [])), task.rebuild or d.get("rebuild", False)
    if d.get("commit"):
        task.sent.append(d["commit"])
    if d.get("ask", True):
        s._ask_you("held", d["why"], agent, task.id, ts)


def _on_task_cancelled(s: State, ts: float, d: dict) -> None:
    task = s.tasks[d["id"]]
    s._settle_held(task, "secret")
    _over(s, task)
    task.recover = task.recover and d.get("outside", False)  # after your own /cancel there is nothing to ask
    task.status, task.message, task.ended_at = CANCELLED, d.get("why", ""), ts
    s._mistake(ts, task.id, d)
    if task.kind == RULES:
        unwanted = [x["text"] for x in task.parts]
        s.learned = [x for x in s.learned if x["text"] not in unwanted]
        if not d.get("rewrite"):
            s.refused = _joined(s.refused, unwanted)[-MISTAKES_KEPT:]


# ---- the workflow: asks, and what agents say about each other's work --------------


def _on_ask_created(s: State, ts: float, d: dict) -> None:
    s.asks[d["id"]] = Ask(
        d["id"], d["text"], ts, d.get("priority", "normal"), d.get("issue", 0), list(d.get("deps", [])), unplanned=d.get("unplanned", ""),
    )  # fmt: skip
    s.next_ask = max(s.next_ask, int(d["id"][1:]) + 1)


def _on_ask_changed(s: State, ts: float, d: dict) -> None:
    s.asks[d["id"]].priority = d["priority"]


def _on_ask_planned(s: State, ts: float, d: dict) -> None:
    """The tasks follow as events of their own, or after your yes."""
    ask = s.asks[d["id"]]
    ask.planned_by, ask.unplanned, ask.done_when = d.get("by", ask.planned_by), d.get("why", ""), d.get("done_when", ask.done_when)
    ask.parts = list(d.get("parts", []))


def _on_ask_cancelled(s: State, ts: float, d: dict) -> None:
    ask = s.asks[d["id"]]
    ask.cancelled, ask.parts = True, []
    for n in [n for n, x in s.approvals.items() if x.data.get("ask") == ask.id]:
        del s.approvals[n]


def _on_ask_together(s: State, ts: float, d: dict) -> None:
    ask = s.asks[d["id"]]
    ask.commit, ask.base, ask.score, ask.score_before = d["commit"], d.get("base", ""), d.get("score", ""), d.get("before", "")


def _on_ask_graded(s: State, ts: float, d: dict) -> None:
    ask = s.asks[d["id"]]
    ask.graded_by, ask.verdict, ask.remarks, ask.changed = d["by"], d["text"], d.get("remarks", []), []
    ask.fulfilled = d["ok"]
    s._mistake(ts, ask.id, d)
    if d.get("again"):  # it goes back, and is graded once more
        ask.sent_back, ask.commit, ask.grade = ask.sent_back + 1, "", None
        return
    ask.grade = d["grade"]
    _retell(s, ask)


def _on_ask_ungraded(s: State, ts: float, d: dict) -> None:
    s.asks[d["id"]].ungraded = d["why"]


def _on_ask_reopened(s: State, ts: float, d: dict) -> None:
    """You sent it back after the judge had the last word."""
    ask = s.asks[d["id"]]
    ask.grade, ask.commit, ask.ungraded, ask.sent_back = None, "", "", 0


def _retell(s: State, ask: Ask) -> None:
    for name in ask.tasks:
        s.tasks[name].retell = s.tasks[name].status == IN_REVIEW


def _on_verified(s: State, ts: float, d: dict) -> None:
    task = s.tasks[d["id"]]
    task.verified, task.verified_at, task.tried, task.unverified = d["by"], d["commit"], d["text"], ""
    task.remarks, task.retell = d.get("remarks", []), task.status == IN_REVIEW


def _on_unverified(s: State, ts: float, d: dict) -> None:
    task = s.tasks[d["id"]]
    task.unverified, task.remarks = d["why"], d.get("remarks", task.remarks)


def _on_part(s: State, ts: float, d: dict) -> None:
    """One task of a plan, or one lesson."""
    s.tasks[d["id"]].parts.append(d["part"])


def _on_finding(s: State, ts: float, d: dict) -> None:
    s.tasks[d["id"]].remarks.append(d["found"])


def _on_learned(s: State, ts: float, d: dict) -> None:
    s.learned += d["lessons"]
    del s.mistakes[: d["used"]]


def _on_written(s: State, ts: float, d: dict) -> None:
    """The change with the lessons is ready for you. No agent has touched it."""
    task = s.tasks[d["id"]]
    _set_work(task, d)
    task.status, task.saved, task.parts, task.ended_at = PASSED, task.head, d["words"], ts


# ---- locks and questions --------------------------------------------------------


def _on_locked(s: State, ts: float, d: dict) -> None:
    agent = s.agents[d["agent"]]
    task = s.tasks[d["task"]]
    for path, number in d["files"]:
        s.locks[paths.key(path)] = Lock(path, agent.code, task.id, number, ts)
        s.next_lock = max(s.next_lock, number + 1)
        if path.startswith(RESOURCE):
            continue
        _recent(agent.touched, path, 40)
        if path not in task.files:
            task.files.append(path)
    s.claims.pop(agent.code, None)


def _on_released(s: State, ts: float, d: dict) -> None:
    for path in d["files"]:
        lock = s.locks.get(paths.key(path))
        if lock and lock.agent == d["agent"]:
            del s.locks[paths.key(path)]


def _on_lock_waiting(s: State, ts: float, d: dict) -> None:
    s.claims[d["agent"]] = Claim(d["agent"], d["task"], list(d["paths"]), s.seq + 1, ts)


def _on_asked(s: State, ts: float, d: dict) -> None:
    s.agents[d["agent"]].question = s._ask_you("question", d["text"], d["agent"], d["task"], ts, {"variable": d["variable"]} if "variable" in d else None)


def _on_answered(s: State, ts: float, d: dict) -> None:
    approval = s.approvals.pop(d["number"])
    if approval.agent:
        s.agents[approval.agent].question = None
        s.inbox.setdefault(approval.agent, []).append(
            [True, f"Answer to your question \"{approval.text}\": {d['text']}"]
        )


# ---- other things that need you -----------------------------------------------------


def _on_needs_you(s: State, ts: float, d: dict) -> None:
    number = s._ask_you(d["kind"], d["text"], d.get("agent"), d.get("task"), ts, d.get("data"))
    if d.get("blocks"):
        s.agents[d["agent"]].blocked = number


def _on_decided(s: State, ts: float, d: dict) -> None:
    """You approved or denied something other than a question or a held task."""
    s.approvals.pop(d["number"], None)
    s.allowed = _joined(s.allowed, d.get("allow", []))
    for agent in s.agents.values():
        if agent.blocked == d["number"]:
            agent.blocked, agent.aside = None, not d.get("allow")


def _on_main_moved(s: State, ts: float, d: dict) -> None:
    s.main = d["commit"]


def _on_numbered(s: State, ts: float, d: dict) -> None:
    s.next_task, s.next_ask = max(s.next_task, d["next"]), max(s.next_ask, d.get("asks", 0))


def _on_records(s: State, ts: float, d: dict) -> None:
    s.records_pr = d["pr"]


_HANDLERS = {
    "synapse.started": _on_started,
    "synapse.shut_down": _on_shut_down,
    "goal.set": _on_goal,
    "setting.changed": _on_setting,
    "note.saved": _on_note,
    "notice": _on_notice,
    "agent.joined": _on_agent_joined,
    "agent.reopened": _on_agent_reopened,
    "agent.closed": _on_agent_closed,
    "agent.left": _on_agent_left,
    "agent.window": _on_agent_window,
    "agent.workspace": _on_agent_workspace,
    "agent.restarting": _on_agent_restarting,
    "agent.effort": _on_agent_effort,
    "agent.level": _on_agent_level,
    "agent.runs": _on_agent_runs,
    "agent.stale": _on_agent_stale,
    "agent.seen": _on_agent_seen,
    "agent.permission": _on_agent_permission,
    "agent.stopped": _on_agent_stopped,
    "agent.halted": _on_agent_halted,
    "agent.resumed": _on_agent_resumed,
    "agent.paused": _on_agent_paused,
    "agent.with_you": _on_agent_with_you,
    "agent.role": _on_agent_role,
    "agent.removed": _on_agent_removed,
    "message.sent": _on_message_sent,
    "messages.read": _on_messages_read,
    "task.created": _on_task_created,
    "task.changed": _on_task_changed,
    "task.offered": _on_task_offered,
    "task.missed": _on_task_missed,
    "task.prepared": _on_task_prepared,
    "task.takein": _on_task_takein,
    "task.merged_in": _on_task_merged_in,
    "task.saved": _on_task_saved,
    "task.updated": _on_task_updated,
    "task.tidied": _on_task_tidied,
    "task.recovered": _on_task_recovered,
    "task.accepted": _on_task_accepted,
    "task.progress": _on_task_progress,
    "task.reminded": _on_task_reminded,
    "task.checking": _on_task_checking,
    "task.returned": _on_task_returned,
    "task.passed": _on_task_passed,
    "task.in_review": _on_task_in_review,
    "task.done": _on_task_done,
    "task.queued": _on_task_queued,
    "task.held": _on_task_held,
    "task.cancelled": _on_task_cancelled,
    "task.verified": _on_verified,
    "task.unverified": _on_unverified,
    "task.written": _on_written,
    "ask.created": _on_ask_created,
    "ask.changed": _on_ask_changed,
    "ask.planned": _on_ask_planned,
    "ask.cancelled": _on_ask_cancelled,
    "ask.together": _on_ask_together,
    "ask.graded": _on_ask_graded,
    "ask.ungraded": _on_ask_ungraded,
    "ask.reopened": _on_ask_reopened,
    "job.part": _on_part,
    "job.finding": _on_finding,
    "lessons.learned": _on_learned,
    "lock.granted": _on_locked,
    "lock.waiting": _on_lock_waiting,
    "lock.released": _on_released,
    "question.asked": _on_asked,
    "question.answered": _on_answered,
    "needs_you": _on_needs_you,
    "decided": _on_decided,
    "main.moved": _on_main_moved,
    "tasks.numbered": _on_numbered,
    "records.saved": _on_records,
}
