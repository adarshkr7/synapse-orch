"""The real background process with real (simulated) agent processes, killed without warning."""

import os
import subprocess
import sys
import time
from collections import Counter

import pytest

from synapse.core import workflow
from synapse.core.kernel import Refused
from synapse.core.log import EventLog
from synapse.core.state import OVER, State
from synapse.host import processes, wire


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("SYNAPSE_HOME", str(tmp_path / "home"))
    for name, value in (("PACE", "0.2"), ("CHECK", "0.1"), ("REVIEW", "0.3")):
        monkeypatch.setenv(f"SYNAPSE_DEMO_{name}", value)
    root = tmp_path / "project"
    root.mkdir()
    data = wire.ensure_running(root, "--demo")
    wire.call(data, "config", name="workflow", value="direct")
    yield root, data
    pids = [a.pid for a in replay(data).agents.values()]
    if wire.alive(data):
        wire.call(data, "shut_down")
    until(lambda: not (data / "address.json").exists() or not wire.alive(data))
    left = [p for p in pids if processes.running(p)]
    for pid in left:
        processes.end(pid)
    assert not left, "sessions were left running"


def until(condition, limit=20.0):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if result := condition():
            return result
        time.sleep(0.05)
    raise AssertionError("it took too long")


def replay(data) -> State:
    log, state = EventLog(data / "events.db"), State()
    for event in log.read_verified():
        state.apply(event)
    log.close()
    return state


def kill(data) -> None:
    pid = wire.address(data)["pid"]
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)  # only itself, not the agents
    else:
        os.kill(pid, 9)
    until(lambda: not processes.running(pid))


def test_only_one_process_and_only_with_the_secret(project):
    root, data = project
    first = wire.address(data)
    kill(data)
    begin = time.monotonic()
    with pytest.raises(wire.NotRunning):
        wire.call(data, "hello")
    assert time.monotonic() - begin < 0.5, "a dead process must be noticed at once"
    wire.ensure_running(root, "--demo")
    assert wire.address(data)["secret"] != first["secret"]
    first = wire.address(data)
    again = subprocess.run([sys.executable, "-m", "synapse.host.service", str(root)], timeout=20)
    assert again.returncode == 0 and wire.address(data) == first and wire.alive(data)
    (data / "address.json").write_text((data / "address.json").read_text().replace(first["secret"], "0" * 32))
    assert not wire.alive(data)
    (data / "address.json").write_text((data / "address.json").read_text().replace("0" * 32, first["secret"]))


def test_killed_again_and_again_while_agents_work(project):
    root, data = project
    wire.call(data, "open", cli="claude", count=2)
    wire.call(data, "open", cli="codex", count=2)
    until(lambda: len(replay(data).agents) == 4)
    promised = [wire.call(data, "add", text=f"Improve src/part{i % 3}.py")["task"] for i in range(12)]
    for _ in range(6):
        time.sleep(1.2)
        kill(data)
        wire.ensure_running(root, "--demo")
        promised.append(wire.call(data, "add", text="Improve docs/guide.md")["task"])
    until(lambda: all(t.status in OVER for t in replay(data).tasks.values()), 45)
    state = replay(data)
    assert set(promised) == set(state.tasks), "nothing confirmed was lost, nothing was invented"
    assert len(state.agents) == 4 and not state.locks and not state.claims
    accepted, passed = Counter(), Counter()
    log = EventLog(data / "events.db")
    offers = {}
    for e in log.read_verified():
        if e.kind in ("task.offered", "task.returned"):
            offers[e.data["id"]] = offers.get(e.data["id"], 0) + 1
        elif e.kind == "task.accepted":
            accepted[e.data["id"], offers[e.data["id"]]] += 1
        elif e.kind == "task.passed":
            passed[e.data["id"]] += 1
    log.close()
    assert max(accepted.values()) == 1, "an offer was accepted twice"
    assert sum(t.status == "done" for t in state.tasks.values()) == len(promised)
    assert max(passed.values()) == 1, "work was repeated"


def test_stop_and_resume_real_processes(project):
    _, data = project
    wire.call(data, "open", cli="claude", count=1)
    code = until(lambda: next(iter(replay(data).agents), None))
    wire.call(data, "add", text="Improve src/auth.py")
    until(lambda: replay(data).locks)
    pid = replay(data).agents[code].pid
    wire.call(data, "stop", agents=["all"])
    until(lambda: not processes.running(pid))
    state = until(lambda: (s := replay(data)).tasks["T1"].status == "held" and s)
    assert state.status_of(state.agents[code]) == "stopped" and not state.locks
    wire.call(data, "resume", agents=["all"])
    until(lambda: replay(data).tasks["T1"].status in OVER, 40)
    assert replay(data).agents[code].pid != pid and len(replay(data).agents) == 1


def test_the_demo_plays_the_whole_workflow_and_is_honest(project):
    _, data = project
    wire.call(data, "config", name="workflow", value="full")
    wire.call(data, "config", name="score", value="python bench.py")
    for cli in ("claude", "codex", "antigravity", "opencode"):
        wire.call(data, "open", cli=cli)
    until(lambda: sum(bool(a.session) for a in replay(data).agents.values()) == 4)
    wire.call(data, "add", text="Fix the login in src/auth.py and add rate limits to src/api.py")
    wire.call(data, "add", text="tell me what src/api.py does")
    code = next(iter(replay(data).agents))
    assert wire.call(data, "add", text="which model are you using", agent=code)["question"]
    s = until(lambda: (s := replay(data)).asks["A1"].tasks and all(workflow.over(s, a) for a in s.asks.values()) and s, 60)
    first = s.asks["A1"]
    parts = [s.tasks[t] for t in first.tasks]
    assert len(parts) == 2 and first.grade and first.score and all(t.verified and t.verified not in t.workers for t in parts)
    assert first.graded_by not in {w for t in parts for w in t.workers}
    replies = [t for t in s.tasks.values() if t.reply]
    assert len(replies) == 2 and all("I am a simulated agent, so there is no model behind me." in t.reply and not t.files for t in replies)


def test_everything_survives_shutdown(project):
    root, data = project
    wire.call(data, "goal", text="Ship version 2")
    wire.call(data, "open", cli="antigravity")
    until(lambda: replay(data).agents)
    wire.call(data, "shut_down")
    until(lambda: not (data / "address.json").exists())
    with pytest.raises(wire.NotRunning):
        wire.call(data, "hello")
    wire.ensure_running(root, "--demo")
    state = replay(data)
    assert state.goal == "Ship version 2" and [state.status_of(a) for a in state.agents.values()] == ["stopped"]
    with pytest.raises(Refused):
        wire.call(data, "add", text=" ")
