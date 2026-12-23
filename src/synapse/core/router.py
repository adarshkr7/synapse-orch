"""Choosing who does what. No model call: instant, free, repeatable and explainable."""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Container, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType

from synapse.core import effort, paths, workflow
from synapse.core.state import JUDGE, LESSONS, PLAN, PRIORITIES, VERIFY, Agent, State, Task

FILES, ROLE, WORDS, BUSY_FILE = 0.6, 0.3, 0.1, 0.2
ITS_JOB, AGAIN, OTHER_CLI, OTHER_MODEL, SAW_IT = 0.6, 0.5, 0.3, 0.15, 0.2  # for jobs, see suits()
RIGHT_EFFORT = 0.15  # saves starting its CLI again
FIRST = {VERIFY: 0, JUDGE: 0, PLAN: 1, "": 2, LESSONS: 3}  # finishing comes before starting
WORTH_WAITING = 0.3  # how much better a busy agent must be
LONGEST_WAIT = {"urgent": 0, "high": 120, "normal": 300, "low": 1200}  # seconds

_WORD = re.compile(r"[A-Za-z][A-Za-z0-9]+")
_FILE = re.compile(r"(?<![\w.])(?:[\w.\-]+[\\/])*[\w\-]+\.[A-Za-z][A-Za-z0-9]{0,7}(?![\w])")
_COMMON = frozenset(
    "the a an and or of to in on for with from by is are be it this that all any add make fix use new please should when".split()
)


def words(text: str) -> list[str]:
    """Lower-case words with simple endings removed, so 'tests' and 'testing' both match 'test'."""
    found = []
    for word in _WORD.findall(re.sub(r"([a-z])([A-Z])", r"\1 \2", text)):
        word = word.lower()
        if word in _COMMON:
            continue
        for ending in ("ing", "ers", "er", "ed", "es", "s"):
            if word.endswith(ending) and len(word) - len(ending) >= 3:
                word = word[: -len(ending)]
                break
        found.append(word)
    return found


def files_involved(state: State, task: Task) -> list[str]:
    """Files named in the prompt, its own files from earlier attempts, and those of tasks it depends on."""
    found: dict[str, None] = {m.replace("\\", "/"): None for m in _FILE.findall(task.text)}
    for path in task.files:
        found[path] = None
    for dep in task.deps:
        for path in state.tasks[dep].files:
            found[path] = None
    return list(found)


def _same(named: str, real: str) -> bool:
    a, b = paths.key(named), paths.key(real)
    return a == b or b.endswith("/" + a)


@dataclass(slots=True)
class Fit:
    score: float
    why: list[str]


def fits(state: State, task: Task, agents: Sequence[Agent]) -> dict[str, Fit]:
    """How well each agent suits the task, from 0 to 1, with reasons."""
    involved = files_involved(state, task)
    wanted = words(task.text)
    pasts = {a.code: words(" ".join(state.tasks[t].text for t in a.history if t != task.id)) for a in agents}
    text = _bm25(wanted, pasts)
    result = {}
    for agent in agents:
        score, why = 0.0, []
        known = [p for p in involved if any(_same(p, t) for t in agent.touched)]
        if known:
            score += FILES * len(known) / len(involved)
            why.append("recently changed " + ", ".join(known[:3]))
        role = set(words(agent.role))
        shared = role & set(wanted)
        if shared:
            score += ROLE * min(1.0, len(shared) / min(len(role), 2))
            why.append(f"its role is {agent.role}")
        if text[agent.code] > 0:
            score += WORDS * text[agent.code]
            why.append("did similar work before")
        blocked = [p for p in involved for lock in state.locks.values() if lock.agent != agent.code and _same(p, lock.path)]
        if blocked:
            score -= BUSY_FILE
            why.append(f"{blocked[0]} is locked by someone else")
        if right := _right_effort(state, task, agent):
            score += RIGHT_EFFORT
            why.append(right)
        result[agent.code] = Fit(score, why)
    return result


def _right_effort(state: State, task: Task, a: Agent) -> str:
    wanted = effort.step(state, task)
    return f"its effort is {wanted} already" if wanted and effort.now(a) == wanted else ""


def suits(state: State, job: Task, agents: Sequence[Agent]) -> dict[str, Fit]:
    """The same for jobs. Leaves out everyone who would look at their own work."""
    no = workflow.barred(state, job)
    able = [a for a in agents if a.code not in no]
    if job.kind == PLAN:
        found = fits(state, job, able)
    else:
        found = {a.code: Fit(0.0, []) for a in able}
    authors: set[str] = set()
    seen: set[str] = set()
    if job.kind == VERIFY:
        authors = set(state.tasks[job.about].workers)
    elif job.kind == JUDGE:
        authors = workflow.writers(state, state.asks[job.about])
        seen = {t.verified for t in workflow.tasks(state, state.asks[job.about])}
    wrote = [state.agents[w] for w in authors if w in state.agents]
    for a in able:
        fit = found[a.code]
        if workflow.suits_role(a, job.kind):
            fit.score += ITS_JOB
            fit.why.append(f"its role is {a.role}")
        if job.prefer == a.code:
            fit.score += AGAIN
            fit.why.append("it did this job last time")
        if wrote:
            fit.why.append("it did not work on this")
        if wrote and all(w.cli != a.cli for w in wrote):
            fit.score += OTHER_CLI
            fit.why.append("it is another CLI than the author's")
        elif wrote and a.model and all(w.model != a.model for w in wrote):
            fit.score += OTHER_MODEL
            fit.why.append("it is another model than the author's")
        if job.kind != PLAN and (right := _right_effort(state, job, a)):  # fits has counted it for a plan
            fit.score += RIGHT_EFFORT
            fit.why.append(right)
        if a.code in seen:
            fit.score -= SAW_IT
    return found


def _bm25(query: list[str], docs: dict[str, list[str]], k1: float = 1.5, b: float = 0.75) -> dict[str, float]:
    """Classic text ranking, scaled so that the best match gets 1."""
    counts = {code: Counter(doc) for code, doc in docs.items()}
    average = sum(map(len, docs.values())) / max(1, len(docs)) or 1.0
    scores = dict.fromkeys(docs, 0.0)
    for term in set(query):
        having = sum(1 for c in counts.values() if c[term])
        if not having:
            continue
        rarity = math.log(1 + (len(docs) - having + 0.5) / (having + 0.5))
        for code, count in counts.items():
            if count[term]:
                scores[code] += rarity * count[term] * (k1 + 1) / (count[term] + k1 * (1 - b + b * len(docs[code]) / average))
    best = max(scores.values(), default=0.0)
    return {code: s / best if best else 0.0 for code, s in scores.items()}


@dataclass(slots=True)
class Choice:
    task: str
    agent: str
    why: list[str]


def choose(
    state: State, free: Sequence[Agent], busy: Sequence[Agent], waited: dict[str, float], coming: Container[str] = (),
    booked: Mapping[str, str] = MappingProxyType({}),
) -> list[Choice]:
    """Match ready tasks with free agents.

    ``waited`` says how many seconds each task has been ready. ``coming`` are
    agents whose session is being opened, or is between two turns: a task that
    was theirs waits for them, but not forever. ``booked`` are tasks whose agent
    is chosen already, and only has to start again with another effort.
    """
    if not free:
        return []
    ready = [t for t in state.tasks.values() if state.ready(t)]
    overdue = {t.id for t in ready if t.kind != LESSONS and waited.get(t.id, 0.0) >= LONGEST_WAIT[t.priority]}
    ready.sort(  # equal ones stay in the order in which they were created
        key=lambda t: (
            t.kind == LESSONS,
            t.id not in overdue,
            LONGEST_WAIT[t.priority] - waited.get(t.id, 0.0) if t.id in overdue else -PRIORITIES.index(t.priority),
            FIRST.get(t.kind, 2),
        )
    )
    everyone, busy_codes = [*free, *busy], {a.code for a in busy}
    free_codes = [a.code for a in free]
    allowed: dict[str, dict[str, Fit]] = {t.id: {booked[t.id]: Fit(1.0, [])} for t in ready if booked.get(t.id) in free_codes}
    free = [a for a in free if a.code not in booked.values()]
    open_codes = [a.code for a in free]
    for task in ready:
        if task.id in booked:
            continue
        if len(allowed) >= 4 * len(free_codes) and task.id not in overdue:
            break  # far more work than agents: the first ones in line are enough
        if task.job:
            able = suits(state, task, [a for a in free if task.pinned in (None, a.code)])
            if able:
                allowed[task.id] = able
            continue
        fit = fits(state, task, everyone)
        soon = task.prefer in coming and task.id not in overdue
        new = task.started_at is None  # then its planner is only a good choice, not worth waiting for while it is busy
        only = task.pinned or (task.prefer if soon or task.prefer in (open_codes if new else fit) else None)
        if only:
            if only in open_codes:
                name = "you chose it" if task.pinned else "it planned this and knows the code" if new and task.ask else "it worked on this task before"
                allowed[task.id] = {only: Fit(1.0, [name])}
            continue
        spare = "" if task.id in overdue else workflow.kept_out(state, task)
        here = {code: fit[code] for code in open_codes if code != spare}
        if not here:
            continue
        if task.id not in overdue and busy_codes:
            best_busy = max((fit[c].score for c in busy_codes if c != spare), default=0.0)
            if best_busy - max(f.score for f in here.values()) >= WORTH_WAITING:
                continue
        allowed[task.id] = here
    chosen = _first_in_line(allowed)
    pairs = _best_match(chosen, free_codes, allowed)
    return [Choice(t, a, allowed[t][a].why or ["it was free"]) for t, a in pairs]


def _first_in_line(allowed: dict[str, dict[str, Fit]]) -> list[str]:
    """Take tasks in order, as long as every task taken so far can still get its own agent."""
    owner: dict[str, str] = {}

    def place(task: str, tried: set[str]) -> bool:
        for agent in allowed[task]:
            if agent not in tried:
                tried.add(agent)
                if agent not in owner or place(owner[agent], tried):
                    owner[agent] = task
                    return True
        return False

    return [t for t in allowed if place(t, set())]


def _best_match(tasks: list[str], agents: list[str], allowed: dict[str, dict[str, Fit]]) -> list[tuple[str, str]]:
    """The combination with the highest total score (Hungarian method). Needs no more tasks than agents."""
    n, m = len(tasks), len(agents)
    if not n:
        return []
    never = 1e6
    cost = [[-allowed[t][a].score if a in allowed[t] else never for a in agents] for t in tasks]
    u, v, match = [0.0] * (n + 1), [0.0] * (m + 1), [0] * (m + 1)
    for i in range(1, n + 1):
        match[0], j0 = i, 0
        least, used, way = [math.inf] * (m + 1), [False] * (m + 1), [0] * (m + 1)
        while True:
            used[j0] = True
            i0, delta, j1 = match[j0], math.inf, 0
            for j in range(1, m + 1):
                if not used[j]:
                    reduced = cost[i0 - 1][j - 1] - u[i0] - v[j]
                    if reduced < least[j]:
                        least[j], way[j] = reduced, j0
                    if least[j] < delta:
                        delta, j1 = least[j], j
            for j in range(m + 1):
                if used[j]:
                    u[match[j]] += delta
                    v[j] -= delta
                else:
                    least[j] -= delta
            j0 = j1
            if not match[j0]:
                break
        while j0:
            match[j0] = match[way[j0]]
            j0 = way[j0]
    return sorted((tasks[match[j] - 1], agents[j - 1]) for j in range(1, m + 1) if match[j])
