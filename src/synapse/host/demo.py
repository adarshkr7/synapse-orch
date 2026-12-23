"""``synapse demo``: simulated agents, checks that only wait a moment, and a simulated person who merges."""

from __future__ import annotations

import asyncio
import os
import random
import subprocess
import sys

from synapse.core import workflow
from synapse.core.settings import value
from synapse.core.state import CHECKED, IN_REVIEW, QUEUED, RULES, Agent
from synapse.host import processes
from synapse.host.work import Job, Work


class DemoWork(Work):
    def needed(self) -> list[Job]:
        return [*super().needed(), *(("person", t.id, t.attempt) for t in self.state.tasks.values() if t.status == IN_REVIEW)]

    def _spawn(self, a: Agent) -> subprocess.Popen[bytes]:
        # A new session each time: after a crash, one that was just starting may still join, and then the second is refused.
        command = [sys.executable, "-m", "synapse.agents.adapters.simulated", str(self.service.data), "--session", a.session or f"sim-{a.code}-{os.urandom(3).hex()}", "--code", a.code]
        options = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True}
        with open(self.service.data / "simulated.log", "ab") as out:
            return subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=out, stderr=out, **options)  # type: ignore[call-overload]

    async def _open(self, code: str, _: int) -> None:
        a = self.state.agents[code]
        if processes.running(a.pid, a.born):  # it starts again, for another effort
            await asyncio.to_thread(processes.end, a.pid)
        process = self._spawn(a)
        for _i in range(200):
            await asyncio.sleep(0.1)
            if not a.opening:
                return
            if process.poll() is not None:
                break
        self._report("open_failed", agent=code, why="its session did not start")

    async def _check(self, task: str, attempt: int) -> None:
        if not self.state.tasks[task].files:  # nothing was changed, so what the agent wrote is the result
            self._report("checked", task=task, attempt=attempt, ok=True, unchanged=True)
            return
        await asyncio.sleep(float(os.environ.get("SYNAPSE_DEMO_CHECK", "2")))
        if random.random() < 0.85:
            self._report("checked", task=task, attempt=attempt, ok=True, head=f"demo-{task}-{attempt}", result="(simulated) All tests passed.")
        else:
            self._report("checked", task=task, attempt=attempt, ok=False, why="(simulated) One test failed: test_edge_case expected 3, got 4.")

    async def _prepare(self, task: str, attempt: int) -> None:
        self._report("prepared", task=task, attempt=attempt, agent=self.state.tasks[task].agent)

    async def _publish(self, task: str, attempt: int) -> None:
        await asyncio.sleep(min(1, float(os.environ.get("SYNAPSE_DEMO_REVIEW", "6")) / 6))
        self._report("in_review", task=task, head=self.state.tasks[task].head)

    async def _person(self, task: str, attempt: int) -> None:
        await asyncio.sleep(float(os.environ.get("SYNAPSE_DEMO_REVIEW", "6")))
        self._report("merged", task=task)

    async def _update(self, task: str, attempt: int) -> None:
        t = self.state.tasks[task]
        await asyncio.sleep(float(os.environ.get("SYNAPSE_DEMO_CHECK", "2")))
        more = {"words": [*t.parts, *(x for x in self.state.learned if x not in t.parts)]} if t.kind == RULES else {"result": "(simulated) All tests passed."}
        self._report("updated", task=task, old=t.head, ok=True, head=f"{t.head}+", stack=[], has={}, **more)

    async def _tidy(self, task: str, attempt: int) -> None:
        self._report("tidied", task=task)

    async def _gather(self, ask: str, _: int) -> None:
        s = self.state
        heads = {t.id: t.head for t in workflow.tasks(s, s.asks[ask]) if t.status in CHECKED}
        score = {"score": f"0.{random.randint(80, 95)}", "before": f"0.{random.randint(60, 79)}"} if value(s.settings, "score") else {}
        self._report("together", ask=ask, heads=heads, commit=f"demo-{ask}-{'-'.join(heads.values())}", base="demo", **score)

    async def _write(self, task: str, attempt: int) -> None:
        if self.state.tasks[task].status == QUEUED:
            self._report("written", task=task, words=list(self.state.learned), head=f"demo-{task}", changed=["AGENTS.md"], result="(simulated) Only the lessons change.")

