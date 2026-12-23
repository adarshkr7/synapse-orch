"""A kernel with a fake clock, and a check of the rules that must never break."""

from __future__ import annotations

import itertools

from synapse.core import locks, paths, workflow
from synapse.core.kernel import Kernel, Refused
from synapse.core.log import EventLog
from synapse.core.state import ACTIVE, ASSIGNED, CHECKED, CHECKING, DEPTH, DONE, HELD, IN_REVIEW, OFFERED, OVER, PASSED, PLAN, RULES, VERIFY, State


class World:
    def __init__(self, path, start=0, steps="direct"):
        self.path, self.time = path, 1000.0 + start
        self.codes = itertools.count(start * 1000 + 1)
        self.numbers = itertools.count(1000)
        self.commits = itertools.count(start * 1000 + 1)
        self.stale = []  # what the next change of a workspace makes out of date
        self.stacks = {}  # as of the last look
        self.trouble = lambda: False  # says when the git side finds a secret, a conflict or a failed test
        self.k = self.open()
        if steps not in ("", self.k.state.settings.get("workflow")):  # most tests are about one task and need no planner
            self.k.handle("config", {"name": "workflow", "value": steps})

    def open(self) -> Kernel:
        def digits():
            return next(self.numbers) % 10000

        k = Kernel(EventLog(self.path), lambda: self.time, lambda: f"code{next(self.codes)}", digits)
        k.handle("start", {})
        return k

    def crash(self) -> None:
        """Lose everything that was only in memory, then start again from the log."""
        before = self.k.state.digest()
        self.k.log.close()
        log = EventLog(self.path)
        state = State()
        for event in log.read_verified():
            state.apply(event)
        log.close()
        assert state.digest() == before, "replaying the log must give the same state"
        self.k = self.open()
        self.do_jobs()

    def do(self, op, **args):
        self.time += 0.01
        reply = self.k.handle(op, args)
        self.do_jobs()
        return reply

    quick = ("workspace", "prepare", "save", "merge", "update", "tidy", "drop", "gather", "write")

    def do_jobs(self) -> None:
        """What the git side of Synapse would do, with made-up commits."""
        for _ in range(50):
            todo = [j for j in self.k.jobs() if j[0] in self.quick]
            if not todo:
                return
            self.do_job(todo[0])
        raise AssertionError(f"these jobs never end: {todo}")

    def do_job(self, job) -> None:
        kind, name, attempt = job
        s = self.k.state
        t = s.tasks.get(name)
        secret = [{"path": "a.py", "line": 1, "what": "a key", "print": f"print{next(self.commits)}"}]
        if kind == "merge" and self.trouble():
            self.k.handle("blocked_by_secret", {"task": name, "attempt": attempt, "found": secret})
        elif kind == "save" and self.trouble():
            self.k.handle("saved", {"agent": name, "task": s.agents[name].unsaved, "found": secret, "left": True})
        elif kind == "update" and self.trouble():
            self.k.handle("updated", {"task": name, "old": t.head, "ok": False, "why": "It conflicts.", "takein": [o for o in t.stack if s.tasks[o].status not in OVER]})
        elif kind == "gather":
            heads = {o.id: o.head for o in workflow.tasks(s, s.asks[name]) if o.status in CHECKED}
            score = {"score": "0.8", "before": "0.7"} if s.settings.get("score") else {}
            self.k.handle("together", {"ask": name, "heads": heads, "commit": f"all{next(self.commits)}", "base": "main", **score})
        elif kind == "write":
            work = {"head": f"commit{next(self.commits)}", "base": "main", "changed": ["AGENTS.md"], "result": "Only the lessons change."}
            self.k.handle("written", {"task": name, "words": [x for x in s.learned if x["text"] not in s.lessons], **work})
        elif kind == "workspace":
            self.k.handle("workspace", {"agent": name, "path": f"/copies/{name}"})
        elif kind == "prepare":
            have, clash = self.take_in(t)
            work = {"base": t.base or "main", "stack": list(have), "has": have, "clash": clash}
            self.k.handle("prepared", {"task": name, "attempt": attempt, "agent": t.agent, "stale": self.stale, **work})
        elif kind == "merge":
            have, clash = self.take_in(t)
            work = {"stack": list(have), "has": have, "clash": clash, "takein": list(t.takein), "stale": self.stale}
            self.k.handle("merged_in", {"task": name, "attempt": attempt, **work})
        elif kind == "save":
            self.k.handle("saved", {"agent": name, "task": s.agents[name].unsaved, "head": f"save{next(self.commits)}", "left": True})
        elif kind == "update":
            have = {o: s.tasks[o].head for o in t.stack if s.tasks[o].status not in OVER}
            more = {"words": t.parts} if t.kind == RULES else {}
            self.k.handle("updated", {"task": name, "old": t.head, "ok": True, **more, "head": f"commit{next(self.commits)}", "stack": list(have), "has": have})
        elif kind == "tidy":
            self.k.handle("tidied", {"task": name})
        elif kind == "drop":
            self.k.handle("dropped", {"agent": name})

    def take_in(self, t):
        s = self.k.state
        have = {o: h for o, h in t.has.items() if o in t.stack and s.tasks[o].status not in OVER}
        have |= {o: s.tasks[o].head for o in t.takein if o in s.tasks and s.current(s.tasks[o])}
        return have, []

    def checked(self, task, ok=True, files=(), **more):
        t = self.k.state.tasks[task]
        work = {"head": f"commit{next(self.commits)}", "files": None} if ok else {}
        work.pop("files", None)
        if ok:
            work["changed"] = list(files) or list(t.files)
        return self.do("checked", task=task, attempt=t.attempt, ok=ok, **work, **more)

    def refused(self, op, **args) -> str:
        try:
            self.do(op, **args)
        except Refused as error:
            return str(error)
        raise AssertionError(f"{op} should have been refused")

    def pass_time(self, seconds) -> None:
        for _ in range(int(seconds)):
            self.time += 1
            self.k.tick(1.0)
            self.do_jobs()

    # ---- one agent's side ----

    def join(self, name, model="") -> str:
        return self.do("join", session=f"s-{name}", cli=name, model=model)["agent"]

    def listen(self, agent) -> str | None:
        self.k.arrive(self.k.state.agents[agent].session)
        self.do_jobs()
        return self.k.message_for(agent)

    def accept(self, agent, files=()) -> int:
        """Take the offer that is waiting for this agent."""
        self.k.message_for(agent)
        code = self.task_of(agent).code
        return self.do("accept", code=code, files=list(files), done_when="it works")["attempt"]

    def task_of(self, agent):
        return self.k.state.tasks[self.k.state.agents[agent].task]

    def start(self, name, text="Do something", files=()):
        """A new agent with an accepted task: (agent, task id, attempt)."""
        agent = self.join(name)
        self.listen(agent)
        task = self.do("add", text=text, agent=agent)["task"]
        return agent, task, self.accept(agent, files)

    def check_rules(self) -> None:
        s = self.k.state
        owners = {}
        for t in s.tasks.values():
            if t.status in ASSIGNED:
                assert t.agent not in owners, f"{t.agent} has two tasks"
                owners[t.agent] = t.id
                assert s.agents[t.agent].task == t.id
                assert not s.agents[t.agent].removed
            if t.status == OFFERED:
                assert t.code
            if t.status == HELD:
                assert t.message and t.held_for
                assert not t.job or t.kind == PLAN, "a job is never put on hold"
            if t.job:
                assert not t.head and not t.saved and not t.files and t.status not in CHECKED, "a job never changes anything"
                assert t.status not in ASSIGNED or t.agent not in workflow.barred(s, t), "nobody checks their own work"
            assert not t.verified or t.verified not in t.workers and not t.unverified, "verified by its author"
            if t.reply:
                assert not t.head or t.unchanged
        for name in [j[1] for j in self.k.jobs() if j[0] == "publish"]:
            t = s.tasks[name]
            assert t.status == IN_REVIEW or t.status == PASSED and (not t.ask or workflow.looked_at(s, t)), f"{name} would be shown to you before anyone looked at it"
            assert t.status == IN_REVIEW or not workflow.dispute(s, name), "you have not decided yet"
        for t in s.tasks.values():
            if t.verified:
                j = [j for j in s.tasks.values() if j.kind == VERIFY and j.about == t.id and j.status == DONE and j.commit == t.verified_at]
                assert j and t.verified in [x.agent for x in j], "called verified without a verifier"
        for a in s.asks.values():
            assert a.grade is None or a.graded_by and a.graded_by not in {w for t in workflow.tasks(s, a) for w in t.workers if t.id not in a.changed}, "graded by an author"
            for step in workflow.steps(s, a):
                assert step.text or step.how in ("next", "now"), f"{a.id} has no words for {step}"
        for a in s.agents.values():
            assert a.task == owners.get(a.code), f"{a.code} and its task disagree"
            if a.question:
                assert s.approvals[a.question].agent == a.code and s.tasks[a.task].status == ACTIVE
        numbers = [lock.number for lock in s.locks.values()]
        assert len(numbers) == len(set(numbers)) and all(n < s.next_lock for n in numbers)
        for key, lock in s.locks.items():
            assert key == paths.key(lock.path)
            assert s.tasks[lock.task].status in (OFFERED, ACTIVE, CHECKING) and s.agents[lock.agent].task == lock.task
        for c in s.claims.values():
            assert s.tasks[c.task].status == ACTIVE and s.agents[c.agent].task == c.task
        if not s.shut_down:
            assert not locks.find_circle(locks.wait_graph(s)), "a circle was left"
            for c in s.claims.values():
                assert self.k._blocked(s.agents[c.agent], s.tasks[c.task], c.paths, c.seq), "someone waits for nothing"
        for t in s.tasks.values():
            assert t.id not in s.below(t), f"{t.id} is built on itself"
            if t.status == ACTIVE:
                # Something below it may be changed again meanwhile, and take in newer work. It never takes in too much itself.
                assert len(s.below(t)) <= DEPTH or self.stacks.get(t.id) == t.stack, "too much is stacked"
            self.stacks[t.id] = list(t.stack)
