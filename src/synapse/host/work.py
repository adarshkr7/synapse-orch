"""Slow work beside the kernel: workspaces, checks, pull requests, sessions.

The kernel lists what is needed. This starts whatever is not already under way
and reports each result back as an ordinary request. After a crash the kernel
lists the same work again, so every step here is safe to repeat.
"""

from __future__ import annotations

import asyncio
import os
import re
import sys
import time
import traceback
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

from synapse.agents import sessions
from synapse.core import workflow
from synapse.core.kernel import Refused
from synapse.core.settings import value
from synapse.core.state import ACTIVE, CHECKED, CHECKING, DEPTH, DONE, IN_REVIEW, JUDGE, LESSONS, MAIN, OVER, QUEUED, RULES, VERIFY, Task
from synapse.core.texts import cut, promise
from synapse.host import lessons, processes, records
from synapse.host.checks import Result, Runner, Stopped
from synapse.host.git import Git, GitError
from synapse.host.github import GitHub, Offline
from synapse.host.workspaces import Below, Made, Order, SecretFound, Workspaces, compose

if TYPE_CHECKING:
    from synapse.host.service import Service

T = TypeVar("T")
Job = tuple[str, str, int]


_ONLY_LESSONS = "Only the marked section with lessons changes, so nothing was tested."


class Work:
    """Starts jobs and keeps track of them. What the jobs do is up to the subclass."""

    def __init__(self, service: Service) -> None:
        self.service = service
        self.running: dict[Job, asyncio.Task[None]] = {}
        self._told: dict[str, float] = {}

    @property
    def state(self):  # noqa: ANN201
        return self.service.kernel.state

    def needed(self) -> list[Job]:
        return self.service.kernel.jobs()

    def look(self) -> None:
        """Start what is needed and not yet under way."""
        for job in self.needed():
            if job not in self.running and not self.service.over.is_set():
                self.running[job] = asyncio.create_task(self._do(job))

    async def _do(self, job: Job) -> None:
        kind, name, attempt = job
        try:
            await getattr(self, "_" + kind)(name, attempt)
        except Stopped:
            return
        except Offline as error:
            self._tell_once("offline", f"GitHub cannot be reached, so Synapse keeps trying: {cut(str(error), 200)}")
            await asyncio.sleep(20)
        except Exception as error:
            traceback.print_exc()
            self._tell_once(f"{kind} {name}", f"Could not {kind} {name}: {cut(str(error), 400)}")
            await asyncio.sleep(30)  # then it is tried again
        finally:
            self.running.pop(job, None)

    def _tell_once(self, key: str, text: str) -> None:
        """The same problem is mentioned once an hour, however often it is tried again."""
        if time.monotonic() - self._told.get(key, -3600) >= 3600:
            self._told[key] = time.monotonic()
            self._report("tell", text=text)

    def _report(self, op: str, **args: Any) -> dict[str, Any]:
        return self.service.handle(op, args)

    async def start(self) -> None:
        pass

    async def env_changed(self) -> None:
        pass

    async def _close(self, code: str, _: int) -> None:
        a = self.state.agents[code]
        if processes.running(a.pid, a.born):
            await asyncio.to_thread(processes.end, a.pid)
        for _i in range(200):
            if not processes.running(a.pid, a.born):
                break
            await asyncio.sleep(0.05)
        self._report("closed", agent=code, asked=True)

    async def close_all(self) -> None:
        """Synapse is shutting down: end the sessions it opened, and stop everything still running here."""
        for task in list(self.running.values()):
            task.cancel()
        mine = [a for a in self.state.agents.values() if a.opened_by_synapse and (not a.closed or a.opening)]
        await asyncio.gather(*(self._close(a.code, 0) for a in mine), return_exceptions=True)


@dataclass
class Verdict:
    ok: bool
    why: str = ""
    reason: str = ""  # set when it is not this task's fault
    takein: tuple[str, ...] = ()
    result: str = ""
    tested_with: tuple[str, ...] = ()


class RealWork(Work):
    def __init__(self, service: Service) -> None:
        super().__init__(service)
        self.git = Git(service.root)
        self.spaces = Workspaces(self.git, service.data)
        self.runner = Runner(self.spaces, service.data)
        self.github: GitHub | None = None
        self.branch = "main"
        self.poll = float(os.environ.get("SYNAPSE_POLL", "60"))
        self._one_git = asyncio.Lock()  # quick steps, one after the other
        self._folder: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)  # one change of a workspace at a time
        self._turn = asyncio.Lock()  # checks, in the order in which tasks finish
        self._ready = asyncio.Event()
        self._fetched = -1e9
        self._saved_at: dict[str, float] = {}
        self.recording = asyncio.Lock()
        self.recorded_at, self.recorded_seq = -1e9, -1  # when the records were last brought up to date
        self._loops: list[asyncio.Task[None]] = []
        self._scores: dict[tuple[str, str], tuple[str, str]] = {}  # (files, command) -> what it gave
        self._env_seen: object = None  # the .env files as every agent has them

    async def _step(self, what: Callable[..., T], *args: Any) -> T:
        """One quick git step, beside the loop but never two at once."""
        settings, allowed = dict(self.state.settings), list(self.state.allowed)

        def run() -> T:
            self.spaces.configure(settings, allowed)
            self.runner.configure(settings)
            return what(*args)

        async with self._one_git:
            return await asyncio.to_thread(run)

    # ---- the project ------------------------------------------------------------------------

    async def start(self) -> None:
        self._loops.append(asyncio.create_task(self._begin()))

    async def _begin(self) -> None:
        while True:
            try:
                self.github, problem = await asyncio.to_thread(GitHub.find, self.git)
                self.branch = await asyncio.to_thread(self.git.main_name, self.github is not None)
                if problem:
                    self._tell_once("github", problem)
                if not await self._newest(fetch=True):
                    raise Refused(f"The branch {self.branch} has no commit yet. Agents can start as soon as it has one.")
                self._report("number", **await self._step(self._first_free_numbers))
                break
            except Exception as error:
                if not isinstance(error, Refused | Offline):
                    traceback.print_exc()
                self._tell_once("start", str(error))
                await asyncio.sleep(5)
        self._ready.set()
        if not self.state.settings.get("test") and (found := suggest_test(self.service.root)):
            self._tell_once("test", f"No test command is set, so finished work is only merged, not tested. This project looks like: /config test {found}")
        records.read_settings(self.service)
        self._loops.append(asyncio.create_task(self._again(self._look_at_main, lambda: self.poll if self.github else min(self.poll, 5))))
        self._loops.append(asyncio.create_task(self._again(self._save_everyone, lambda: 60)))
        self._loops.append(asyncio.create_task(self._again(self.env_changed, lambda: 3)))
        self._loops.append(asyncio.create_task(self._again(self._keep_records, lambda: min(self.poll, 30))))
        self.service.follow_up()

    async def _again(self, what: Callable[[], Any], pause: Callable[[], float]) -> None:
        while True:
            try:
                await what()
            except Offline as error:
                self._tell_once("offline", f"GitHub cannot be reached, so Synapse keeps trying: {cut(str(error), 200)}")
            except Exception as error:
                traceback.print_exc()
                self._tell_once(what.__name__, f"Something went wrong, and is tried again: {cut(str(error), 300)}")
            await asyncio.sleep(pause())

    async def close_all(self) -> None:
        self.runner.stop()
        for loop in self._loops:
            loop.cancel()
        await super().close_all()
        for a in list(self.state.agents.values()):  # everyone is stopped now, so this is the last version
            if a.unsaved and not a.blocked:
                try:
                    await self._save(a.code, 0)
                except Exception:
                    traceback.print_exc()
        self.git.close()

    def _first_free_numbers(self) -> dict[str, int]:
        """Numbers go on after those of an earlier Synapse here: its branches, and the records it left in main."""
        refs = self.git("for-each-ref", "--format=%(refname)", "refs/heads/synapse/", "refs/remotes/origin/synapse/", "refs/synapse/checked/")
        if self.github:
            refs += self.github.remote("ls-remote", "origin", "refs/heads/synapse/*")
        main = f"refs/remotes/origin/{self.branch}" if self.github else f"refs/heads/{self.branch}"
        refs += "".join("\n/" + name.rpartition("/")[2] for name in self.git.names("ls-tree", "-z", "--name-only", main, ".synapse/tasks/", ".synapse/asks/"))
        return {name: max((int(n) for n in re.findall(rf"/{letter}(\d+)", refs)), default=0) + 1 for name, letter in (("next", "T"), ("asks", "A"))}

    async def _newest(self, fetch: bool = False) -> str:
        """The newest commit of main. Fetched at most every 20 seconds unless it matters."""

        def look() -> str:
            if not self.github:
                return self.git.commit_of(f"refs/heads/{self.branch}")
            if fetch or time.monotonic() - self._fetched > 20:
                try:
                    self.github.remote("fetch", "-q", "origin", f"+refs/heads/{self.branch}:refs/remotes/origin/{self.branch}")
                    self._fetched = time.monotonic()
                except Offline:
                    if fetch:
                        raise
            return self.git.commit_of(f"refs/remotes/origin/{self.branch}")

        return await self._step(look)

    def order(self, t: Task, main: bool = False) -> Order:
        s = self.state

        def below(i: str) -> Below:
            o = s.tasks[i]
            if o.status == DONE:
                return Below(i, o.pushed or o.head, "done")
            return Below(i, o.head, "gone" if o.status in OVER else "current" if s.current(o) else "open")

        return Order(
            agent=t.agent or "", task=t.id, attempt=t.attempt, looks=bool(t.job or t.group), commit=t.commit if t.kind in (VERIFY, JUDGE) else "", base=t.base, saved=t.saved, rebuild=t.rebuild,
            stack=[below(i) for i in t.stack], has=dict(t.has), takein=[below(i) for i in t.takein if i != MAIN], main=main or MAIN in t.takein,
        )  # fmt: skip

    # ---- workspaces ------------------------------------------------------------------------------

    async def _workspace(self, agent: str, _: int) -> None:
        await self._ready.wait()
        async with self._folder[agent]:
            folder = await self._step(self.spaces.create, self.spaces.of(agent), await self._newest())
        self._report("workspace", agent=agent, path=folder.as_posix())

    async def _drop(self, agent: str, _: int) -> None:
        async with self._folder[agent]:
            await self._step(self.spaces.remove, self.spaces.of(agent))
        self._report("dropped", agent=agent)

    async def _prepare(self, task: str, attempt: int) -> None:
        await self._ready.wait()
        t = self.state.tasks[task]
        agent, o = t.agent or "", self.order(t)
        reply: dict[str, Any] = {"task": task, "attempt": attempt, "agent": agent}
        async with self._folder[agent]:
            main = await self._newest(fetch=any(b.status == "done" for b in o.stack))
            try:
                made = await self._step(self.spaces.prepare, o, main)
            except SecretFound as error:
                self._report("prepared", **reply, problem="secret", found=[f.to_dict() for f in error.found])
                return
            if t.edits or t.kind in (VERIFY, JUDGE):  # the others only look, so they need not wait for this
                ready = await asyncio.to_thread(self.runner.prepare, self.spaces.of(agent))
            else:
                ready = Result(True)
            if t.kind == LESSONS:
                made["lessons"] = await self._step(lessons.known, self.git, main)
        if ready.ok:
            self._report("prepared", **reply, **made)
        else:
            self._report("prepared", **reply, stale=made["stale"], problem="setup", why=ready.text)

    async def _merge(self, task: str, attempt: int) -> None:
        t = self.state.tasks[task]
        agent, o, takein = t.agent or "", self.order(t), list(t.takein)
        async with self._folder[agent]:
            main = await self._newest(fetch=o.main)
            try:
                made = await self._step(self.spaces.merge_in, o, main)
            except SecretFound as error:  # it cannot be saved like this, so the task starts a new round without it
                self._report("blocked_by_secret", task=task, attempt=attempt, found=[f.to_dict() for f in error.found])
                return
        self._report("merged_in", task=task, attempt=attempt, takein=takein, **made)

    async def _save(self, agent: str, _: int) -> None:
        a = self.state.agents[agent]
        task = a.unsaved or ""
        async with self._folder[agent]:
            try:
                head = await self._step(self.spaces.save_left, agent, task, a.aside)
            except SecretFound as error:
                self._report("saved", agent=agent, task=task, left=True, found=[f.to_dict() for f in error.found])
                return
        self._report("saved", agent=agent, task=task, head=head, left=True)

    async def save_progress(self, agent: str) -> None:
        """Save without interrupting the agent."""
        a = self.state.agents[agent]
        t = self.state.tasks.get(a.task or "")
        if not t or t.status != ACTIVE or not t.edits or t.takein:
            return
        self._saved_at[agent] = time.monotonic()
        async with self._folder[agent]:
            if a.task != t.id:
                return
            try:
                head = await self._step(self.spaces.save, self.spaces.of(agent), f"synapse/work/{t.id}-{t.attempt}", f"{t.id}: work in progress")
                self._report("saved", agent=agent, task=t.id, head=head)
            except SecretFound as error:
                self._report("saved", agent=agent, task=t.id, found=[f.to_dict() for f in error.found])

    async def env_changed(self) -> None:
        """Bring the agents' .env files up to date, and wake those who asked for a variable that is there now."""
        env = self.spaces.env
        await asyncio.to_thread(env.files, 60)
        if (now := env.stamp()) == self._env_seen:
            return
        self._env_seen = now
        await self._step(self.spaces.share_env)
        for number, x in list(self.state.approvals.items()):
            name = x.data.get("variable")
            if name and (file := await asyncio.to_thread(env.gives, name)) and number in self.state.approvals:
                self._report("answer", number=number, text=f"{name} is in {file} in your copy now.")

    async def _save_everyone(self) -> None:
        """Every ten minutes, in case nobody reports anything."""
        for a in list(self.state.agents.values()):
            if a.task and time.monotonic() - self._saved_at.setdefault(a.code, time.monotonic()) >= 600:
                await self.save_progress(a.code)

    # ---- checks -------------------------------------------------------------------------------------

    async def _check(self, task: str, attempt: int) -> None:
        async with self._turn:
            t = self.state.tasks[task]
            if t.status != CHECKING or t.attempt != attempt:
                return
            agent, folder = t.agent or "", self.spaces.of(t.agent or "")
            mine = {"task": task, "attempt": attempt}
            async with self._folder[agent]:
                marks = await self._step(self.spaces.marks_left, folder, t.clash)
                if marks:
                    self._report("checked", **mine, ok=False, why=f"There are still conflict marks in {', '.join(marks)}.")
                    return
                files = await self._step(self._changed, t, folder)
                if taken := self._report("claim_changed", **mine, files=files)["taken"]:
                    held = ", ".join(f"{f} (locked by {who})" for f, who in taken.items())
                    why = f"You also changed files that others are working on: {held}. Call lock with them and end your turn, or undo those changes."
                    self._report("checked", **mine, ok=False, why=why)
                    return
                if not files and not t.clash:  # what its agent wrote is all there is, so there is nothing to test
                    self._report("checked", **mine, ok=True, unchanged=True)
                    return
                try:
                    message = f"{task}: {t.title}" + (f"\n\n{t.summary}" if t.summary else "")
                    head = await self._step(self.spaces.save, folder, f"synapse/work/{task}-{attempt}", message)
                except SecretFound as error:
                    found = [f.to_dict() for f in error.found]
                    where = ", ".join(f"{f['path']} line {f['line']} ({f['what']})" for f in found)
                    self._report("checked", **mine, ok=False, why=f"This must not be saved: {where}. Remove it, or ask if it is a false alarm.", found=found)
                    return
            self._report("saved", agent=agent, task=task, head=head)
            made, v, changed = await self._judge(t, head)
            if v.ok:
                await self._step(self._pin, task, made.head)
                unchanged = await self._step(lambda: self.git.tree(made.head) == self.git.tree(made.under))
                self._report(
                    "checked", **mine, ok=True, unchanged=unchanged, head=made.head, base=made.base, stack=made.stack, has=made.has, changed=changed,
                    result=v.result, tested_with=list(v.tested_with),
                )  # fmt: skip
            else:
                self._report("checked", **mine, ok=False, why=v.why, reason=v.reason, takein=list(v.takein))

    def _changed(self, t: Task, folder: Path) -> list[str]:
        """Files that this task changed itself, including what is not saved yet."""
        start = t.base or self.git.commit_of("HEAD", folder)
        own = [*self.git.own_files(start, self.git.commit_of("HEAD", folder)), *self.spaces.changes(folder)]
        real = set(self.git.names("diff", "--name-only", "--no-renames", "-z", start, "--", *own, cwd=folder)) if own else set()
        new = set(self.git.names("ls-files", "--others", "--exclude-standard", "-z", cwd=folder))
        return [f for f in dict.fromkeys(own) if f in real or f in new]

    def _pin(self, task: str, head: str) -> None:
        """Commits made without a branch would otherwise be cleaned up by git one day."""
        self.git("update-ref", f"refs/synapse/checked/{task}", head)

    async def _judge(self, t: Task, head: str) -> tuple[Made, Verdict, list[str]]:
        """Bring one version of a task up to date, then test it alone and with all other finished work."""
        main = await self._newest(fetch=True)
        s, o = self.state, self.order(t, main=True)
        before = await self._step(self.git.contains, head, main)
        made = await self._step(compose, self.git, o, head, main)
        changed = await self._step(self._net_changes, made)
        parents = [b.id for b in o.stack if b.status == "current"]
        renew = (*([] if before else [MAIN]), *parents)
        if made.clash:
            return made, Verdict(False, f"It conflicts with newer work in {', '.join(made.clash)}. Your copy now contains both versions.", takein=(MAIN, *parents)), changed
        tested = bool(value(s.settings, "test"))
        alone = await self._test(made.head)
        if not alone.ok and (await self._test(made.head)).ok:
            self._report("tell", text=f"A test is unreliable: with the same code of {t.id} it failed once and then passed.\n{cut(alone.text, 600)}")
        elif not alone.ok:
            if made.head != made.under and not (await self._test(made.under)).ok:
                return made, Verdict(False, f"This already fails without {t.id}, so nobody is blamed. It is tried again when {self.branch} changes.\n{alone.text}", "broken"), changed
            return made, Verdict(False, "\n".join(filter(None, [alone.text, promise(s, sorted(made.has))])), takein=renew), changed
        family = s.below(t) | {t.id}
        others = [x for x in s.tasks.values() if s.current(x) and x.kind != RULES and x.id not in family and t.id not in s.below(x)]
        others.sort(key=lambda x: x.ended_at or 0)
        heads = [(x.id, x.head) for x in others]
        final, clashing = await self._step(self._together, made.head, heads)
        if clashing:
            return made, self._send_with(t, clashing, f"It changes the same lines as {clashing}, which finished first."), changed
        if heads and tested and not (first := await self._test(final)).ok:
            if (await self._test(final)).ok:
                self._report("tell", text=f"A test is unreliable: {t.id} together with other finished work failed once and then passed.\n{cut(first.text, 600)}")
            else:
                culprit = await self._find(made, heads)
                if not culprit:
                    return made, Verdict(False, f"The other finished work already fails together without {t.id}, so nobody is blamed.\n{first.text}", "broken"), changed
                return made, self._send_with(t, culprit, f"It passes alone but fails together with {culprit}, which finished first.\n{first.text}"), changed
        result = "All tests passed." if tested else "No test command is set, so it was only checked that everything merges."
        return made, Verdict(True, result=result, tested_with=tuple(i for i, _ in heads)), changed

    def _send_with(self, t: Task, other: str, why: str) -> Verdict:
        """The agent gets the other work into its copy, so that it can see and fix the clash."""
        if len(self.state.below(t, [other])) > DEPTH:
            return Verdict(False, f"{why}\nToo much unmerged work is stacked already, so it waits until something is merged.", "merge", (other,))
        return Verdict(False, "\n".join([why, f"{other} is now merged into your copy.", promise(self.state, [other])]), takein=(other,))

    def _net_changes(self, made: Made) -> list[str]:
        own = set(self.git.own_files(made.base, made.head))
        return [f for f in self.git.names("diff", "--name-only", "--no-renames", "-z", made.under, made.head) if f in own]

    def _together(self, head: str, others: list[tuple[str, str]]) -> tuple[str, str]:
        """Everything finished in one commit, and the first task that does not fit."""
        for name, other in others:
            head, clash = self.git.merge(head, other, f"Try with {name}")
            if clash:
                return head, name
        return head, ""

    async def _find(self, made: Made, others: list[tuple[str, str]]) -> str:
        """The first task whose work fails together with this one, by halving. Empty if it fails without this one too."""

        async def fails(count: int, start: str) -> bool:
            commit, clash = await self._step(self._together, start, others[:count])
            return bool(clash) or not (await self._test(commit)).ok

        if await fails(len(others), made.under):
            return ""
        good, bad = 0, len(others)
        while bad - good > 1:
            middle = (good + bad) // 2
            if await fails(middle, made.head):
                bad = middle
            else:
                good = middle
        return others[bad - 1][0]

    async def _test(self, commit: str) -> Result:
        async with self._folder["check"]:
            if not value(self.state.settings, "test"):
                return Result(True)
            folder = await self._step(self.runner.place, commit)
            return await asyncio.to_thread(self.runner.try_it, folder)

    async def _update(self, task: str, attempt: int) -> None:
        """What a finished task is built on has changed."""
        async with self._turn:
            t = self.state.tasks[task]
            if not self.state.outdated(t):
                return
            if t.kind == RULES:
                await self._rewrite(t)
                return
            old = t.head
            made, v, changed = await self._judge(t, old)
            if v.ok and await self._step(lambda: self.git.tree(made.head) == self.git.tree(made.under)):
                self._report("merged", task=task)  # nothing of it is left that main does not have
            elif v.ok:
                await self._step(self._pin, task, made.head)
                self._report(
                    "updated", task=task, old=old, ok=True, head=made.head, base=made.base, stack=made.stack, has=made.has, changed=changed,
                    result=v.result, tested_with=list(v.tested_with),
                )  # fmt: skip
            else:
                self._report("updated", task=task, old=old, ok=False, why=v.why, reason=v.reason, takein=list(v.takein))

    # ---- the workflow, ARCHITECTURE.md section 9 ---------------------------------------------------------

    async def _gather(self, ask: str, _: int) -> None:
        """All of an ask in one commit, and your score command on it."""
        async with self._turn:
            s = self.state
            a = s.asks[ask]
            if a.commit or not workflow.complete(s, a):
                return
            parts = [t for t in workflow.tasks(s, a) if t.status in CHECKED]
            heads = {t.id: t.head for t in parts}
            main = await self._newest(fetch=True)
            # What you have merged already belongs to it too, so the judge compares with the time before that.
            older = [t.base for t in workflow.tasks(s, a) if t.status == DONE and t.base]
            commit, clash = await self._step(self._together, main, list(heads.items()))
            if clash:
                self._report("together", ask=ask, heads=heads, why=f"{clash} no longer fits together with the rest of it")
                return
            base = await self._step(self._oldest, [main, *older])
            await self._step(self._pin, ask, commit)
            score = before = ""
            if workflow.wants_score(s):
                (score, trouble), (before, _) = await self._score(commit), await self._score(base)
                if trouble:
                    self._report("tell", text=f"The score command gives no score for {ask}. Nobody is blamed for that.\n{cut(trouble, 600)}")
        self._report("together", ask=ask, heads=heads, commit=commit, base=base, score=score, before=before if score else "")

    def _oldest(self, commits: list[str]) -> str:
        found = commits[0]
        for c in commits[1:]:
            found = c if self.git.contains(found, c) else found
        return found

    async def _score(self, commit: str) -> tuple[str, str]:
        async with self._folder["check"]:
            command = value(self.state.settings, "score")
            key = (await self._step(self.git.tree, commit), command)
            if key not in self._scores:
                folder = await self._step(self.runner.place, commit)
                self._scores[key] = await asyncio.to_thread(self.runner.measure, folder)
            return self._scores[key]

    async def _write(self, task: str, attempt: int) -> None:
        """The change that brings lessons to all agents. You decide about it, so it is an ordinary change."""
        t, main = self.state.tasks[task], await self._newest(fetch=True)
        if t.status == QUEUED:
            made = await self._lessons(t, main, main, self.state.learned)
            if made.problem:
                self._tell_once("lessons", made.problem)
                await asyncio.sleep(30)
                return
            await self._step(self._pin, task, made.head)
            self._report("written", task=task, words=made.words, head=made.head, base=main, changed=made.changed, result=_ONLY_LESSONS)

    async def _rewrite(self, t: Task) -> None:
        """More lessons, or a newer main. What you changed in its pull request stays."""
        s, old, main = self.state, t.head, await self._newest(fetch=True)
        ours, there = {x["text"] for x in t.parts}, await self._step(compose, self.git, self.order(t, main=True), old, main)
        if there.clash:
            made = await self._lessons(t, main, main, s.learned)
        else:
            made = await self._lessons(t, there.head, main, [x for x in s.learned if x["text"] not in ours])
            made.words = [x for x in s.learned if x["text"] in ours or x in made.words] if made.changed else []
        if made.problem:
            self._report("updated", task=t.id, old=old, ok=False, why=made.problem)
            return
        await self._step(self._pin, t.id, made.head)
        self._report("updated", task=t.id, old=old, ok=True, words=made.words, head=made.head, base=main, stack=[], has={}, changed=made.changed, result=_ONLY_LESSONS)

    async def _lessons(self, t: Task, on: str, main: str, learned: list[dict[str, str]]) -> lessons.Written:
        clis = {a.cli for a in self.state.agents.values() if not a.removed}
        return await self._step(lessons.commit, self.git, self.service.data / "lessons.index", on, main, list(learned), clis, f"{t.id}: {t.title}")

    async def marks_left(self, agent: str) -> list[str]:
        t = self.state.tasks.get(self.state.agents[agent].task or "")
        return await self._step(self.spaces.marks_left, self.spaces.of(agent), t.clash) if t and t.clash else []

    # ---- pull requests ---------------------------------------------------------------------------------

    async def _publish(self, task: str, attempt: int) -> None:
        t = self.state.tasks[task]
        head, branch, body, title = t.head, f"synapse/{task}", self._describe(t), f"{task}: {t.title}"
        if not self.github:
            await self._step(self.git, "update-ref", f"refs/heads/{branch}", head)
            self._report("in_review", task=task, head=head)
            return
        hub, pushed, number = self.github, t.pushed, t.pr

        def publish() -> tuple[str, int, str]:
            there = hub.branch_at(branch)
            if there and there not in (head, pushed) and not self.git.contains(head, there):
                hub.remote("fetch", "-q", "origin", f"refs/heads/{branch}")
                if not self.git.contains(head, there):
                    if not self.git.contains(there, head) and not (pushed and self.git.contains(there, pushed)):
                        raise GitError(f"The branch {branch} on GitHub holds something that Synapse did not put there.")
                    return there, 0, "pushed"
            if there != head:
                hub.push(branch, head, there)
            found = hub.view(number) if number else hub.find_pr(branch)
            if found and found.state == "OPEN":
                hub.edit(found.number, body)
            elif not found or not number:
                found = hub.create(branch, self.branch, title, body)
            return head, found.number, found.url

        commit, pr, url = await self._step(publish)
        if url == "pushed":
            await self._step(self._pin, task, commit)
            self._report("outside", task=task, head=commit)
        else:
            self._report("in_review", task=task, head=commit, pr=pr, url=url)

    def _describe(self, t: Task) -> str:
        """For the person who decides. Nothing in here comes from another computer."""
        s = self.state
        agent, ask = s.agents.get(t.agent or ""), s.asks.get(t.ask)
        if t.kind == RULES:
            listed = "\n".join(f"- {x['text']}" + (f" (instead of: {x['replaces']})" if x["replaces"] else "") for x in t.parts)
            names = " and ".join(f"`{f}`" for f in t.changed)
            text = f"Agents wrote these from mistakes in earlier work. Every agent will read them, so look at each one.\n\n{listed}\n\n" \
                   f"They are in a marked section of {names}; nothing outside of it changes. You can edit them here before you merge. If you close this pull request, they are dropped."  # fmt: skip
            return records.private(text, self.service.root)
        parts = [t.text.strip()]
        looked = workflow.verdict_on(s, t)
        if t.verified:
            parts.insert(0, f"> **{looked[0].upper()}{looked[1:]}**\n>\n" + "\n".join(f"> {x}" for x in t.tried.splitlines()))
        elif looked:
            parts.insert(0, f"> **{looked[0].upper()}{looked[1:]}**")
        if ask and (ask.grade is not None or ask.ungraded):
            grade = workflow.grade_of(s, ask)
            words = [f"> **All of {ask.id}: {grade}.**", *([f"> {workflow.score_of(ask).capitalize()}."] if ask.score else []), *(f"> {x}" for x in ask.verdict.splitlines() if ask.verdict)]
            parts.insert(1 if looked else 0, "\n".join(words))
        elif ask and ask.score:
            parts.insert(1 if looked else 0, f"> {workflow.score_of(ask).capitalize()}.")
        if ask and len(ask.tasks) > 1:
            others = [f"{o.id}{f' ({o.url})' if o.url else ''}: {cut(' '.join(o.text.split()), 100)}" for o in workflow.tasks(s, ask) if o.id != t.id]
            parts.append(f"**Part of {ask.id}**\n\n{ask.text.strip()}\n\nThe other parts:\n" + "\n".join(f"- {o}" for o in others))
        if t.remarks:
            parts.append("**Remarks of its verifier**\n\n" + "\n".join(f"- {what} ({proof})" for _, what, proof in t.remarks))
        if t.summary:
            parts.append(f"**What was done**\n\n{t.summary}")
        if t.wanted or t.done_when:
            parts.append("**Counts as done when**\n\n" + "\n".join(filter(None, [t.wanted, t.done_when])))
        tested = t.result + (f" Tested together with {', '.join(t.tested_with)}." if t.tested_with else "")
        facts = [f"- Agent: {agent.code} ({' '.join(filter(None, [agent.cli, agent.model]))})" if agent else "", f"- Checks: {tested}"]
        facts.append(f"- Files: {', '.join(f'`{f}`' for f in t.changed[:30])}{' …' if len(t.changed) > 30 else ''}")
        parts.append("\n".join(filter(None, facts)))
        if t.issue:
            parts.append(f"Closes #{t.issue}")
        return records.private("\n\n".join(parts), self.service.root)

    async def _tidy(self, task: str, attempt: int) -> None:
        t = self.state.tasks[task]
        merged, number, head = t.status == DONE, t.pr, t.head

        def tidy() -> None:
            if self.github and number:
                if merged:
                    self.github.delete(f"synapse/{task}")
                else:
                    self.github.close(number, "This task was cancelled in Synapse.")
            if merged:
                self.git.try_("branch", "-q", "-D", f"synapse/{task}") if self.git.commit_of(f"refs/heads/synapse/{task}") == head else None
                if not t.recover:
                    self.spaces.sweep({task})

        await self._step(tidy)
        self._report("tidied", task=task)

    async def _look_at_main(self) -> None:
        """What did you do on GitHub, or in git?"""
        s = self.state
        waiting = [t for t in s.tasks.values() if t.pushed and t.status not in OVER]
        if self.github and waiting:
            hub = self.github
            known = await asyncio.to_thread(hub.open_ones)
            for t in waiting:
                if t.pr:
                    pr = known.get(t.pr) or await asyncio.to_thread(hub.view, t.pr)
                    await self._look_at_pr(t, pr)
        busy = waiting or any(t.status not in OVER for t in s.tasks.values())
        if self.github and not busy:
            return
        before, main = s.main, await self._newest(fetch=True)
        if not main or main == before:
            return
        if not self.github and before:
            for t in [t for t in waiting if s.tasks[t.id].status not in OVER]:
                if await self._step(self._arrived, t.pushed, before, main):
                    self._report("merged", task=t.id)
        self._report("main", commit=main)
        for t in [t for t in s.tasks.values() if t.status == IN_REVIEW and t.pushed == t.head and s.current(t)]:
            made = await self._step(compose, self.git, self.order(t, main=True), t.head, main)
            if made.clash and t.status == IN_REVIEW:
                self._report("send_back", task=t.id, commit=t.pushed, why=f"It conflicts with the newest {self.branch} in {', '.join(made.clash)}.", takein=[MAIN])

    def _arrived(self, head: str, before: str, main: str) -> bool:
        """Did main contain this work at any point since the last look? Later commits may already have changed it again."""
        steps = self.git("rev-list", "--first-parent", "--max-count=200", f"{before}..{main}").split()
        return any(self.git.included(head, c) for c in [*steps, main])

    async def _look_at_pr(self, t: Task, pr: Any) -> None:
        if pr.state == "MERGED":
            await self._newest(fetch=True)
            self._report("merged", task=t.id)
        elif pr.state == "CLOSED":
            self._report("rejected", task=t.id)
        elif t.status == IN_REVIEW and pr.head != t.pushed and t.pushed == t.head:
            assert self.github
            await self._step(self.github.remote, "fetch", "-q", "origin", f"refs/heads/synapse/{t.id}")
            if await self._step(self.git.contains, pr.head, t.pushed):
                await self._step(self._pin, t.id, pr.head)
                self._report("outside", task=t.id, head=pr.head)
        elif t.status == IN_REVIEW and pr.failed and pr.head == t.pushed and t.pushed not in t.sent:
            name, link = pr.failed[0]
            log = await asyncio.to_thread(self.github.log_of, link) if self.github else ""
            names = ", ".join(n for n, _ in pr.failed)
            self._report("send_back", task=t.id, commit=t.pushed, why=f"A check on GitHub failed: {names}.\n{records.private(log, self.service.root)}".strip())

    # ---- for you --------------------------------------------------------------------------------------------

    async def issue(self, number: int) -> dict[str, Any]:
        if not self.github:
            raise Refused("This project is not connected to GitHub.")
        s = self.state
        if any(t.issue == number and t.status not in OVER for t in s.tasks.values()) or any(a.issue == number and not workflow.over(s, a) for a in s.asks.values()):
            raise Refused(f"There is already a task for issue {number}.")
        try:
            text, who, trusted = await asyncio.to_thread(self.github.issue, number)
        except (GitError, Offline) as error:
            raise Refused(f"Issue {number} cannot be read: {error}") from None
        why = "" if trusted else f"{who}, who wrote issue {number}, cannot change this repository. Read the task before you approve it."
        return self._report("add", text=f"{text}\n\n(GitHub issue #{number})", issue=number, approve=why) | {"held": bool(why)}

    async def _keep_records(self) -> None:
        await records.keep(self)

    # ---- sessions --------------------------------------------------------------------------------------------

    async def show(self, agent: str) -> dict[str, Any]:
        a = self.service.kernel.agent(agent)
        if a.closed and not processes.running(a.pid, a.born):
            raise Refused(f"{a.code} has no window, because it is closed. /resume {a.code[-4:]} opens it again.")
        if a.simulated:
            raise Refused(f"{a.code} is simulated, so it has no window.")
        if not a.pid or not await asyncio.to_thread(processes.show_window, a.pid):
            raise Refused(f"The window of {a.code} cannot be brought to the front from here. Look for it in the taskbar.")
        return {"agent": a.code}

    async def _open(self, code: str, _: int) -> None:
        a = self.state.agents[code]
        while not a.workspace:
            await asyncio.sleep(0.2)
        if sessions.first(self.service, a):
            name = sessions.ADAPTERS[a.cli].NAME
            self._tell_once(f"trust {a.cli}", f"{name} opens in this project for the first time. It may ask in its window whether you trust this folder, and it can only join after your answer. Later windows open minimised; /show brings one to the front.")
        try:
            pid = await asyncio.to_thread(sessions.open_window, self.service, a)
        except Exception as error:
            if processes.running(a.pid, a.born):  # it was to start again, and nobody would look after the old window
                await asyncio.to_thread(processes.end, a.pid)
            self._report("open_failed", agent=code, why=str(error))
            return
        self._report("window", agent=code, pid=pid, born=processes.born(pid))
        before, silent = a.session, sessions.types_join(a)
        for i in range(1200):  # you may have to answer a question in the window first
            await asyncio.sleep(0.25)
            if a.removed:
                await asyncio.to_thread(processes.end, pid)
                return
            if not a.opening or a.session != before:  # it joined, and may already have to open again for a new conversation
                return
            if not processes.running(pid):
                self._report("open_failed", agent=code, why="its window was closed, or the CLI ended right away")
                return
            if silent and sessions.listens(self.service, a):
                silent = False
                await asyncio.sleep(1)  # it draws its prompt
                await asyncio.to_thread(processes.type_into, pid, f"synapse join {code}")
            if i == 80:
                self._tell_once(f"open {code}", f"{code} has not joined yet. /show {code[-4:]} brings its window to the front: its CLI may be asking you something. Otherwise type there: synapse join {code}")
        self._report("open_failed", agent=code, why="it did not join within 5 minutes")


def suggest_test(root: Path) -> str:
    """A likely test command, judged by the files in the project."""
    python = "uv run pytest" if (root / "uv.lock").exists() else f"{'python' if sys.platform == 'win32' else 'python3'} -m pytest"
    if (root / "package.json").exists() and '"test"' in (root / "package.json").read_text(encoding="utf-8", errors="replace"):
        tool = "pnpm" if (root / "pnpm-lock.yaml").exists() else "yarn" if (root / "yarn.lock").exists() else "npm"
        return f"{tool} test"
    for name, test in (("Cargo.toml", "cargo test"), ("go.mod", "go test ./..."), ("pyproject.toml", python), ("tests", python), ("Makefile", "make test")):
        if (root / name).exists():
            return test
    return ""

