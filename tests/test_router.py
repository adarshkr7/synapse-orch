import itertools
import random
import os
import time

from synapse.core import router
from synapse.core.state import ACTIVE, Agent, Lock, State, Task


def state(agents=(), tasks=()):
    s = State()
    for code in agents:
        s.agents[code] = Agent(code, "claude", "", code)
    for i, text in enumerate(tasks, 1):
        s.tasks[f"T{i}"] = Task(f"T{i}", text, 0.0)
        s.next_task = i + 1
    return s


def choose(s, busy=(), waited=None):
    free = [a for a in s.agents.values() if a.code not in busy]
    return {c.task: c for c in router.choose(s, free, [s.agents[b] for b in busy], waited or {})}


def test_the_agent_that_knows_the_file_gets_it():
    s = state(["a-1", "b-2", "c-3"], ["Fix the bug in auth.py"])
    s.agents["b-2"].touched = ["src/auth.py"]
    choice = choose(s)["T1"]
    assert choice.agent == "b-2" and "src/auth.py" in choice.why[0] or "auth.py" in choice.why[0]


def test_role_and_similar_work():
    s = state(["a-1", "b-2"], ["Write tests for the parser"])
    s.agents["b-2"].role = "tester"
    assert choose(s)["T1"].agent == "b-2"
    s = state(["a-1", "b-2"], ["Improve the parser speed"])
    s.tasks["T9"] = Task("T9", "Rewrite the parser", 0.0, status="done")
    s.agents["b-2"].history = ["T9"]
    assert choose(s)["T1"].agent == "b-2"


def test_a_locked_file_counts_against():
    s = state(["a-1", "b-2"], ["Change api.py"])
    s.locks["api.py"] = Lock("api.py", "b-2", "T5", 1, 0.0)
    assert choose(s)["T1"].agent == "b-2"


def test_waits_for_an_expert_but_not_forever():
    s = state(["a-1", "b-2"], ["Fix auth.py"])
    s.agents["b-2"].touched = ["auth.py"]
    s.tasks["T5"] = Task("T5", "other", 0.0, status=ACTIVE, agent="b-2")
    s.agents["b-2"].task = "T5"
    assert not choose(s, busy=["b-2"], waited={"T1": 299})
    assert choose(s, busy=["b-2"], waited={"T1": 300})["T1"].agent == "a-1"
    s.tasks["T1"].priority = "urgent"
    assert choose(s, busy=["b-2"])["T1"].agent == "a-1"


def test_overdue_then_priority_then_age():
    s = state(["a-1"], ["first", "second", "third"])
    s.tasks["T3"].priority = "high"
    assert list(choose(s)) == ["T3"]
    assert list(choose(s, waited={"T1": 400, "T2": 500})) == ["T2"]


def test_the_best_combination_wins_not_the_first_match():
    rng = random.Random(4)
    for _ in range(60):
        n, m = rng.randint(1, 4), rng.randint(4, 5)
        tasks, agents = [f"T{i}" for i in range(n)], [f"a{i}" for i in range(m)]
        allowed = {t: {a: router.Fit(rng.random(), []) for a in agents} for t in tasks}
        got = router._best_match(tasks, agents, allowed)
        total = sum(allowed[t][a].score for t, a in got)
        best = max(sum(allowed[t][a].score for t, a in zip(tasks, order, strict=False)) for order in itertools.permutations(agents, n))
        assert abs(total - best) < 1e-9 and len({a for _, a in got}) == n


def test_a_pinned_task_does_not_push_out_others():
    s = state(["a-1", "b-2"], ["one", "two", "three"])
    s.tasks["T1"].pinned = s.tasks["T2"].pinned = "a-1"
    got = {t: c.agent for t, c in choose(s).items()}
    assert got == {"T1": "a-1", "T3": "b-2"}


def test_fast_enough():
    s = state([f"a-{i}" for i in range(20)], [f"Change src/file{i}.py and test it" for i in range(40)])
    for i, a in enumerate(s.agents.values()):
        a.touched, a.role = [f"src/file{j}.py" for j in range(i, i + 20)], "tester of files"
    times = []
    for _ in range(5):
        begin = time.perf_counter()
        assert len(choose(s)) == 20
        times.append(time.perf_counter() - begin)
    assert min(times) < (0.25 if "CI" in os.environ else 0.05), times  # GitHub's machines are shared, and some are old
