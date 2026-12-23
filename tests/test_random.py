"""Thousands of random requests, with crashes at random moments. The rules must hold after every one."""

import random
from collections import Counter
from pathlib import Path

import pytest
from helpers import World

from synapse.core import workflow
from synapse.core.kernel import Refused
from synapse.core.state import ACTIVE, CHECKING, HELD, IN_REVIEW, JUDGE, LESSONS, MAIN, OFFERED, OVER, PASSED, PLAN, VERIFY, State
from synapse.host.records import Conversation, render
from synapse.tui import views

FILES = ["a.py", "b.py", "c.py", "src/d.py"]


class PowerCut(BaseException):
    pass


class Chaos:
    def __init__(self, path, seed, steps="direct"):
        self.rng, self.w = random.Random(seed), World(path, steps=steps)
        self.promised: set[str] = set()  # tasks Synapse has confirmed
        self.old: list[tuple] = []  # (agent, attempt) pairs that must never work again
        self.done = Counter()
        self.w.trouble = lambda: self.rng.random() < 0.08

    def pick(self, items):
        items = list(items)
        return self.rng.choice(items) if items else None

    def files(self):
        return self.rng.sample(FILES, self.rng.randint(1, 3))

    def step(self):
        r, s, w = self.rng, self.w.k.state, self.w
        agent = self.pick(s.present())
        task = self.pick(s.tasks.values())
        mine = s.tasks.get(agent.task or "") if agent else None
        me = {"agent": agent.code, "attempt": mine.attempt if mine else 0} if agent else {}
        names, weights = (
            ["join", "add", "listen", "accept", "edit", "lock", "report", "ask", "finish", "checked", "answer", "stop", "resume", "pause",
             "closed", "reopen", "cancel", "assign", "retry", "deps", "merged", "rejected", "time", "remove", "late", "ask_all", "with_you", "message", "approve", "deny",
             "main", "in_review", "send_back", "outside", "claim_changed", "takeover", "hand_back", "leave", "limit", "permission", "restart", "priority", "check", "need",
             "job", "skip", "open", "back", "effort", "levels"],
            [3, 8, 22, 16, 12, 10, 3, 2, 12, 14, 4, 1, 3, 1, 1, 3, 1, 2, 2, 2, 4, 1, 3, .3, 3, .5, 1, 2, 3, .3,
             2, 8, 2, 1, 3, .5, 2, .3, .5, 1, .5, 1, 1, .2,
             20, .3, 1, 12, 1, .5],
        )  # fmt: skip
        if self.full:  # a prompt takes many steps now, so there must be time between two disturbances
            calmer = {"cancel": .2, "retry": .3, "remove": .3, "assign": .3, "rejected": .2, "stop": .1, "closed": .5, "takeover": .3, "limit": .3, "send_back": .5, "outside": .5,
                      "resume": 4, "reopen": 3, "job": 2, "checked": 2, "listen": 2, "accept": 2, "merged": 2, "approve": 2}  # fmt: skip
            weights = [w * calmer.get(n, 1) for n, w in zip(names, weights, strict=True)]
        if self.calm:
            weights = [w * (1 if n in ("join", "add", "listen", "accept", "finish", "checked", "answer", "approve", "in_review", "merged", "job", "back", "resume") else 0.05) for n, w in zip(names, weights, strict=True)]
        op = r.choices(names, weights)[0]
        if self.calm and op == "merged":
            task = self.pick(t for t in s.tasks.values() if t.status == IN_REVIEW)
        self.done[op] += 1
        if op == "join" and len(s.present()) < 6:
            w.do("join", session=f"s{r.random()}", cli=r.choice(["claude", "codex", "agy"]), model="")
        elif op == "add" and sum(t.status not in OVER for t in s.tasks.values()) < 12:
            text = r.choice(["work on {}", "work on {}", "work on {}", "what is in {}"]).format(r.choice(FILES))
            made = w.do("add", text=text, agent=agent.code if agent and r.random() < 0.3 else None)
            self.promised.add(made.get("ask") or made["task"])
        elif op == "open" and len(s.present()) < 6:
            w.do("open", cli=r.choice(["claude", "opencode"]), model="m", levels=["low", "high", "max"])
        elif op == "back" and (gone := [j[1] for j in w.k.jobs() if j[0] == "close"]):
            w.do("closed", agent=gone[0])  # its window is gone, as /restart and /stop want it
        elif op == "back" and (a := self.pick(a for a in s.present() if a.opening)):
            w.do("open_failed", agent=a.code, why="it was closed") if r.random() < 0.1 else w.do("join", session=a.session or f"s{r.random()}", cli=a.cli, model="", code=a.code)
        elif op == "effort" and agent:
            w.do("effort", agents=[self.pick([agent.code, "all"])], level=r.choice(["low", "high", "max", "default"]))
        elif op == "levels":
            w.do("config", name="effort", value=r.choice(["none", "verify max", "work high, plan low", "work low, judge max, verify high"]))
        elif op == "listen" and agent and not agent.closed and agent.session:
            w.k.arrive(agent.session)
            w.k.message_for(agent.code)
        elif op == "accept" and mine and mine.status == OFFERED:
            w.do("accept", code=mine.code, files=self.files() if r.random() < 0.5 else [], done_when="")
        elif op == "edit" and agent:
            w.do("edit", session=agent.session, files=self.files())
        elif op in ("lock", "report", "ask", "finish", "message") and mine and mine.status == ACTIVE:
            extra = {"lock": {"files": self.files()}, "finish": {"summary": "It is done."}, "message": {"to": self.pick(s.present()).code, "text": "hi"}}
            w.do(op, **me, **extra.get(op, {"text": "?"}))
        elif op == "checked" and (job := self.pick(j for j in w.k.jobs() if j[0] == "check")):
            work = {"head": f"commit{next(w.commits)}", "changed": self.files()}
            w.do("checked", task=job[1], attempt=job[2], **({"ok": True, **work} if r.random() < 0.7 else {"ok": False, "why": "tests fail", "reason": r.choice(["", "", "", "broken"])}))
        elif op in ("answer", "approve", "deny") and s.approvals:
            w.do(op, number=self.pick(s.approvals), **({"text": "yes"} if op == "answer" else {}))
        elif op in ("stop", "resume", "pause") and agent:
            w.do(op, agents=[self.pick([agent.code, "all"])])
        elif op in ("closed", "remove") and agent:
            w.do(op, agent=agent.code)
        elif op == "reopen" and agent and agent.closed:
            w.do("join", session=agent.session, cli=agent.cli, model="")
        elif op == "with_you" and agent:
            w.do("with_you", session=agent.session)
        elif op == "job" and mine and mine.job and mine.status == ACTIVE:
            self.answer(mine, me)
        elif op == "skip":
            w.do("config", name="skip", value=r.choice(["none", "none", "verify", "judge", "plan", "lessons"]))
        elif op in ("cancel", "retry") and task:
            w.do(op, task=r.choice([task.id, task.id, task.id, task.ask or task.id]), **({"text": "Not like this"} if op == "retry" and r.random() < 0.5 else {}))
        elif op == "assign" and task and agent:
            w.do("assign", task=task.id, agent=agent.code)
        elif op == "deps" and task:
            w.do("deps", task=task.id, on=self.pick(s.tasks))
        elif op in ("merged", "rejected") and task and task.head and task.status not in OVER:  # also while it is being changed again
            w.do(op, task=task.id)
        elif op == "main":
            w.do("main", commit=f"main{r.random()}")
        elif op == "in_review" and (t := self.pick(t for t in s.tasks.values() if t.status == PASSED)):
            ready = [j[1] for j in w.k.jobs() if j[0] == "publish"]
            if t.id in ready:
                assert not t.ask or t.verified or t.unverified or not t.edits, f"{t.id} is shown to you, but nobody looked at it"
                w.do("in_review", task=t.id, head=t.head, pr=1)
        elif op == "send_back" and (t := self.pick(t for t in s.tasks.values() if t.status == IN_REVIEW)):
            w.do("send_back", task=t.id, commit=t.pushed, why="A check on GitHub failed.", takein=r.choice([[], [MAIN]]))
        elif op == "outside" and (t := self.pick(t for t in s.tasks.values() if t.status == IN_REVIEW)):
            w.do("outside", task=t.id, head=f"yours{r.random()}")
        elif op == "claim_changed" and (job := self.pick(j for j in w.k.jobs() if j[0] == "check")):
            w.do("claim_changed", task=job[1], attempt=job[2], files=self.files())
        elif op in ("takeover", "hand_back", "leave", "limit", "permission") and agent and not agent.closed:
            w.do(op, session=agent.session, **{"limit": {"why": "its limit is reached"}, "permission": {"what": "run x"}}.get(op, {}))
        elif op == "restart" and agent:
            w.do("restart", agent=agent.code)
        elif op == "priority" and task:
            w.do("priority", task=task.id, priority=r.choice(["low", "normal", "high", "urgent"]))
        elif op == "check" and task:
            w.do("check", task=task.id)
        elif op == "need":
            w.do("need", kind="records", text="?", data={"allow": ["records:public"]})
        elif op == "ask_all" and s.present():
            w.do("ask_all", text="?")
        elif op == "time":
            w.pass_time(r.choice([1, 5, 130]))
        elif op == "late" and self.old:
            who, attempt = r.choice(self.old)
            seq = w.k.state.seq
            for late in ({"op": "finish", "summary": ""}, {"op": "lock", "files": ["a.py"]}, {"op": "report", "text": "late"}):
                w.refused(late.pop("op"), agent=who, attempt=attempt, **late)
            # The refusals may confirm messages or complete a stop, but they never touch the old task.
            for event in w.k.log.read(seq):
                assert event.kind not in ("task.checking", "task.progress", "lock.waiting"), event

    def answer(self, job, me):
        """An agent answers a job of the workflow, sensibly or not."""
        r, w, s = self.rng, self.w, self.w.k.state
        if job.kind == PLAN:
            if r.random() < 0.1:
                return w.do("reply", **me, text="It is a question.")
            for i in range(r.choice([2, 3] if self.calm else [0, 0, 1, 2, 3, 5])):
                w.do("plan", **me, text=f"part {i} in {r.choice(FILES)}", done_when="it works", after=str(r.randint(1, i)) if i and r.random() < 0.5 else "none")
            return w.do("finish", **me, summary="all of it works")
        if job.kind == LESSONS:
            if r.random() < 0.7:
                w.do("lesson", **me, text=f"Remember rule {r.random()} about the {r.choice(FILES)} file.", replaces=r.choice(["none", "none", "1"]))
            return w.do("finish", **me, summary="")
        good = r.random() < 0.75
        if not good or r.random() < 0.2:
            parts = [job.about] if job.kind == VERIFY else s.asks[job.about].tasks
            w.do("finding", **me, about=r.choice(parts), problem="It fails", evidence="I ran it and it failed")
        w.do("verdict", **me, answer="pass" if good else "fail", text="I ran it", grade=r.randint(0, 10))

    def bring_to_an_end(self):
        """Everyone works normally and you decide quickly: then every prompt must come to an end."""
        w = self.w
        w.trouble = lambda: False
        for a in [a for a in w.k.state.present() if a.opened_by_synapse and not a.session]:
            w.do("join", session=f"late{a.code}", cli=a.cli, model="", code=a.code)
        for name in ("skip", "workflow"):
            w.do("config", name=name, value={"skip": "none", "workflow": "full" if self.full else "direct"}[name])
        while len(w.k.state.present()) < 3:
            w.do("join", session=f"new{len(w.k.state.agents)}", cli="claude", model="")
        self.rng.random = lambda: 0.0  # everything passes from now on
        for _ in range(400):
            s = w.k.state
            if all(t.status in OVER for t in s.tasks.values()):
                assert all(workflow.over(s, a) for a in s.asks.values())
                return
            for number in list(s.approvals):
                if number in s.approvals:
                    w.do("answer", number=number, text="yes") if s.approvals[number].kind == "question" else w.do("approve", number=number)
            for t in list(s.tasks.values()):
                if t.status == HELD:
                    w.do("retry", task=t.id)
            for a in s.present():
                if a.closed:
                    w.do("join", session=a.session, cli=a.cli, model="")
                if a.with_you:
                    w.do("hand_back", session=a.session)
                if a.stopped or a.paused:
                    w.do("resume", agents=[a.code])
                if a.closed or not a.session:
                    w.do("join", session=a.session or f"last{a.code}", cli=a.cli, model="", code=a.code)
                w.listen(a.code)
                mine = s.tasks.get(a.task or "")
                if mine and mine.status == OFFERED and mine.code and (mine.prepared == mine.attempt):
                    w.do("accept", code=mine.code, files=[], done_when="")
                if mine and mine.status == ACTIVE and not a.question and not any(c.agent == a.code for c in s.claims.values()):
                    me = {"agent": a.code, "attempt": mine.attempt}
                    try:
                        if mine.kind in (VERIFY, JUDGE):
                            w.do("verdict", **me, answer="pass", text="fine", grade=9)
                        else:
                            w.do("finish", **me, summary="done")
                    except Refused:
                        pass  # newer work has to be merged in first
            for job in w.k.jobs():
                if job[0] == "close":
                    w.do("closed", agent=job[1])
                elif job[0] == "check":
                    w.do("checked", task=job[1], attempt=job[2], ok=True, head=f"end{s.seq}", changed=["a.py"])
                elif job[0] == "publish":
                    w.do("in_review", task=job[1], head=s.tasks[job[1]].head, pr=1)
            for t in list(s.tasks.values()):
                if t.status == IN_REVIEW and not s.outdated(t):
                    w.do("merged", task=t.id)
            w.check_rules()
            w.pass_time(20)
        left = [(t.id, t.kind, t.status, t.agent, t.message[:60], t.deps, t.stack) for t in w.k.state.tasks.values() if t.status not in OVER]
        raise AssertionError(f"stuck: {left}\n{[(a.code, a.task, a.closed, a.stopped, a.paused, a.with_you, a.blocked, a.unsaved) for a in w.k.state.present()]}\n{w.k.state.approvals}")

    full = calm = False

    def remember_old(self, before):
        for who, attempt, task in before:
            now = self.w.k.state.tasks[task]
            if now.agent != who or now.attempt != attempt or now.status not in (ACTIVE, CHECKING):
                self.old = [*self.old, (who, attempt)][-50:] if self.unique(who, attempt) else self.old

    def unique(self, who, attempt):
        """Attempt numbers are per task, so the agent's current task may have the same number."""
        t = self.w.k.state.tasks.get(self.w.k.state.agents[who].task or "")
        return not t or t.attempt != attempt

    def run(self, steps, crash_every):
        for _ in range(steps):
            s = self.w.k.state
            before = [(t.agent, t.attempt, t.id) for t in s.tasks.values() if t.status == ACTIVE]
            if self.rng.random() < 1 / crash_every:
                self.cut_power()
            try:
                self.step()
            except Refused:
                pass
            except PowerCut:
                self.w.k.log._db.close()
                self.w.k = self.w.open()
                self.w.do_jobs()
            if self.w.k.log.append != self.normal:
                self.w.k.log.append = self.normal = type(self.w.k.log).append.__get__(self.w.k.log)
            self.remember_old(before)
            self.old = [(a, n) for a, n in self.old if self.unique(a, n)]
            self.w.check_rules()
            assert self.promised <= {*self.w.k.state.tasks, *self.w.k.state.asks}, "a confirmed prompt was lost"

    normal = None

    def cut_power(self):
        """The next saved decision is the last thing that happens: on disk, but nobody was told."""
        log = self.w.k.log
        real, left = type(log).append.__get__(log), self.rng.randint(0, 2)

        def append(*args, **kw):
            nonlocal left
            if left < 0:
                raise PowerCut
            left -= 1
            result = real(*args, **kw)
            if left < 0:
                raise PowerCut
            return result

        log.append = append


def everything_can_be_told(log):
    """Every event that can happen has its line in the interfaces and in the records."""
    state, talk = State(), Conversation()
    for e in log.read(0):
        talk._say(e.kind, e.data, e.ts)
        state.apply(e)
        views.describe(e, state)
    assert views.report(state, 0).plain and render(state, talk, Path.home() / "x")["report.md"]


@pytest.mark.parametrize("seed", range(12))
@pytest.mark.parametrize("steps", ["direct", "full", "ask"])
def test_rules_hold_through_random_work_and_crashes(tmp_path, seed, steps):
    c = Chaos(tmp_path / "events.db", seed, steps)
    c.full = steps != "direct"
    c.w.k.log._db.execute("PRAGMA synchronous=OFF")  # speed only; real durability is tested with real processes
    c.run(3000, crash_every=25)
    c.w.crash()
    s = c.w.k.state
    if c.full:
        kinds = Counter(t.kind for t in s.tasks.values() if t.status not in (HELD,))
        assert kinds[PLAN] and kinds[VERIFY] >= 5, kinds
        looked = [e for e in c.w.k.log.read(0) if e.kind in ("task.verified", "task.unverified")]
        assert any(e.kind == "task.verified" for e in looked) or {e.data["why"] for e in looked} == {workflow.OFF}, "some runs switch this step off early"
    c.bring_to_an_end()
    c.w.crash()
    codes, numbers = Counter(), []
    for e in c.w.k.log.read_verified():
        if e.kind in ("task.offered", "task.returned"):
            codes[e.data["code"]] += 1
        elif e.kind == "lock.granted":
            numbers += [n for _, n in e.data["files"]]
    everything_can_be_told(c.w.k.log)
    assert codes and max(codes.values()) == 1, "a one-time code was used twice"
    assert numbers == sorted(set(numbers)), "lock numbers only go up"
    ended = Counter(t.status for t in c.w.k.state.tasks.values())
    assert sum(ended[s] for s in OVER) > 5, ended  # the run really got work done


@pytest.mark.parametrize("seed", range(6))
def test_prompts_are_graded_through_crashes(tmp_path, seed):
    """With fewer disturbances, so that many prompts get as far as the judge."""
    c = Chaos(tmp_path / "events.db", seed, "full")
    c.full = c.calm = True
    c.w.k.log._db.execute("PRAGMA synchronous=OFF")
    c.run(5000, crash_every=15)
    asks = c.w.k.state.asks.values()
    assert sum(a.graded_by != "" for a in asks) >= 2, "the run is there for this"
    c.bring_to_an_end()
    c.w.crash()
    everything_can_be_told(c.w.k.log)
