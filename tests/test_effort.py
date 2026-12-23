"""How hard agents think: what you choose, what a step of the workflow wants, and how a running CLI gets to know it. ARCHITECTURE.md, section 6."""

import json
import os
import shutil
import sys

import pytest
from test_real import compiled, make, template  # noqa: F401  (fixtures)
from test_sessions import windows  # noqa: F401

from synapse.agents.adapters import ADAPTERS, antigravity, claude, codex, opencode
from synapse.agents.connect import Connector
from synapse.core import effort
from synapse.core.kernel import Refused
from synapse.host import processes
from synapse.tui import views

FIVE = ["low", "medium", "high", "xhigh", "max"]


def opened(w, cli="claude", level="", levels=FIVE):
    """An agent whose window Synapse opened, and that listens."""
    code = w.do("open", cli=cli, model="m", effort=level, levels=levels)["agent"]
    return back(w, code)


def back(w, code):
    a = w.k.state.agents[code]
    assert ("open", code, 0) in w.k.jobs()
    w.do("join", session=a.session or f"s-{code}", cli=a.cli, model="", code=code)
    w.listen(code)
    return a


# ---- what you choose --------------------------------------------------------------------


def test_from_the_next_task(world):
    a = opened(world, level="high")
    assert (a.level, effort.says(a)) == ("high", "high")
    world.do("add", text="one", agent=a.code)
    world.accept(a.code)
    assert world.do("effort", agents=[a.code], level="xhigh")["agents"] == [a.code]
    assert effort.says(a) == "high, xhigh from its next task" and not a.closed, "nothing is interrupted"
    session = a.session
    world.do("finish", agent=a.code, attempt=1, summary="done")
    world.listen(a.code)
    world.checked("T1")
    assert not a.opening, "without work there is no reason to start anything again"
    world.do("add", text="two")
    assert a.opening and a.closed and a.level == "xhigh" and a.task is None and a.session == session
    back(world, a.code)
    assert a.session == session and world.task_of(a.code).id == "T2" and world.task_of(a.code).why == ["it was free"]
    world.do("effort", agents=[a.code], level="default")
    assert a.effort == "" and effort.says(a) == "xhigh, its CLI’s default from its next task"


def test_only_levels_that_exist(world):
    a = opened(world, "codex", levels=["low", "medium"])
    assert "It can be low, medium or default" in world.refused("effort", agents=[a.code], level="xhigh")
    assert "none to choose from" in world.refused("effort", agents=[opened(world, "opencode", levels=[]).code], level="high")
    b = world.join("claude")  # you opened this one
    done = world.do("effort", agents=["all"], level="medium")
    assert done["agents"] == [a.code] and done["yours"] == [b] and len(done["without"]) == 1
    assert views.set_effort(world.k.state.agents[b], "medium") == "/effort medium"


def test_sessions_that_you_opened_never_start_again(world):
    b = world.join("claude")
    world.listen(b)
    world.do("config", name="effort", value="work max")
    world.do("add", text="one")
    assert world.task_of(b).id == "T1" and not world.k.state.agents[b].closed


# ---- what a step wants --------------------------------------------------------------------


def test_the_setting(world):
    assert "no step called review" in world.refused("config", name="effort", value="review high")
    assert "no level called huge" in world.refused("config", name="effort", value="verify huge")
    assert "Which level for plan" in world.refused("config", name="effort", value="verify high, plan")
    world.do("config", name="effort", value="verify=high plan: XHIGH")
    assert world.k.state.settings["effort"] == "verify high, plan xhigh"
    world.do("config", name="effort", value="none")
    assert effort.per_step(world.k.state.settings["effort"]) == {}


def test_who_has_it_already_comes_first(world):
    opened(world)
    b = opened(world, level="high")
    world.do("config", name="effort", value="work high")
    world.do("add", text="one")
    assert world.task_of(b.code).id == "T1" and "its effort is high already" in world.task_of(b.code).why


def test_one_agent_starts_again_and_not_everyone(world):
    team = [opened(world) for _ in range(3)]
    world.do("config", name="effort", value="work high")
    world.do("add", text="one")
    again = [a for a in team if a.opening]
    assert len(again) == 1 and all(a.task is None for a in team), "the task waits for the one that starts again"
    world.do("add", text="two", agent=next(a for a in team if a not in again).code)
    assert len([a for a in team if a.opening]) == 2
    back(world, again[0].code)
    assert again[0].task == "T1"


def test_if_it_does_not_come_back(world):
    a, b = opened(world), opened(world)
    world.do("config", name="effort", value="work high")
    world.do("add", text="one")
    lost, other = (a, b) if a.opening else (b, a)
    world.do("open_failed", agent=lost.code, why="its window was closed")
    assert other.opening, "someone else gets the task"
    back(world, other.code)
    assert other.task == "T1"


def test_the_level_of_a_step_does_not_stay(world):
    a = opened(world, level="low")
    world.do("config", name="effort", value="work max")
    world.do("add", text="one")
    back(world, a.code)
    world.accept(a.code)
    world.do("finish", agent=a.code, attempt=1, summary="done")
    world.listen(a.code)
    world.checked("T1")
    assert (a.level, a.effort) == ("max", "low")
    world.do("config", name="effort", value="none")
    world.do("add", text="two")
    assert a.opening and a.level == "low"


def test_the_nearest_level_that_there_is():
    assert effort.nearest("max", ["low", "medium", "high"]) == "high"
    assert effort.nearest("medium", ["none", "low", "high"]) == "low"
    assert effort.nearest("low", ["high", "max"]) == "high"


def test_opencode_changes_it_without_starting_again(world):
    a = opened(world, "opencode")
    world.do("config", name="effort", value="work high")
    world.do("add", text="one")
    assert a.task == "T1" and a.level == "high" and not a.opening and a.code in world.k.retold


# ---- each CLI's own words -------------------------------------------------------------------


def test_commands(tmp_path, monkeypatch):
    for cli in ("CLAUDE", "CODEX", "ANTIGRAVITY"):
        monkeypatch.setenv(f"SYNAPSE_PROGRAM_{cli}", '["x"]')
    assert claude.command("opus", "s1", "go", False, tmp_path, "high") == ["x", "--model", "opus", "--effort", "high", "--resume", "s1", "go"]
    assert codex.command("", "s1", "go", False, tmp_path, "high") == ["x", "resume", "s1", "-c", "model_reasoning_effort=high", "go"]
    assert antigravity.command("", "", "go", False, tmp_path, "max")[4:6] == ["--effort", "max"]
    named = antigravity.command("gemini-helium-low", "", "go", False, tmp_path, "high")
    assert "gemini-helium-high" in named and "--effort" not in named, "it takes no level beside such a name"
    assert opencode.whole("a/b", "high") == "a/b#high" and opencode.whole("a/b", "") == "a/b" and opencode.whole("", "high") == ""
    for a in ADAPTERS.values():
        assert not any(level == "" for level in a.command("", "", "go", False, tmp_path))
        assert isinstance(a.set_effort("high"), str)


def test_codex_keeps_a_list(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    assert codex.levels("m") == ["low", "medium", "high"], "without the list, those that every model has"
    found = [{"slug": "m", "supported_reasoning_levels": [{"effort": x} for x in ("max", "low", "persistent")]}]
    (tmp_path / "models_cache.json").write_text(json.dumps({"models": found}))
    assert codex.levels("m") == ["low", "max"], "in order, and only those that Synapse knows"


# ---- with everything real except the AI --------------------------------------------------------


def test_the_same_window_goes_on(make, windows):  # noqa: F811
    w = make(github=False)
    Connector(w.root, w.data).connect(["claude"])
    with pytest.raises(Refused, match="no effort level ultra. It can be low, medium, high, xhigh, max"):
        w.call("open", cli="claude", model="opus", effort="ultra")
    w.call("open", cli="claude", model="opus", effort="low")
    a = w.until(lambda: next((x for x in w.state.agents.values() if x.session and x.workspace), None))
    w.add("Make one.txt")
    w.ready("T1")
    w.call("effort", agents=[a.code], level="max")
    w.add("Make two.txt")
    w.ready("T2")
    now = w.state.agents[a.code]
    assert now.session == a.session and now.pid != a.pid and now.level == "max" and w.task("T2").agent == a.code
    assert not processes.running(a.pid) and processes.running(now.pid)
    if sys.platform == "win32":
        assert _window(now.pid), "it still has a window"
    w.call("remove", agent=a.code)
    w.until(lambda: not processes.running(now.pid))


def _window(pid):
    import subprocess

    look = "import ctypes, sys; k = ctypes.windll.kernel32; k.FreeConsole(); sys.exit(0 if k.AttachConsole(int(sys.argv[1])) else 1)"
    return subprocess.run([sys.executable, "-c", look, str(pid)], capture_output=True).returncode == 0


@pytest.mark.skipif(not shutil.which("node"), reason="the stand-in for OpenCode needs Node")
def test_opencode_is_told_with_its_next_task(make, windows):  # noqa: F811
    opencode._variants.clear()
    w = make(github=False)
    a = w.agent("opencode")
    w.until(lambda: w.state.agents[a.code].levels)
    w.call("effort", agents=[a.code], level="high")
    w.add("Make one.txt", a)
    a.take()
    assert a.said_model.endswith("#high")


def test_antigravity_comes_back_after_its_window_was_closed(make):
    """It repeats your last prompt with every turn. The one that brings it back must not pass for such a repetition."""
    w = make()
    a = w.agent("antigravity")
    a.end()
    w.add("one", a)
    thread, got = a.waiting
    thread.join(30)
    assert got[0]["decision"] == "continue"  # and its window is closed before its next turn begins
    w.call("closed", agent=a.code)
    assert w.state.agents[a.code].closed
    again = type(a)(w.root, w.data, "antigravity", session=a.session, prompt=f"synapse join {a.code}")
    assert again.code == a.code and not w.state.agents[a.code].closed
    again.take()
    again.finish()
    w.wait("T1", "done", "in review", "passed")


@pytest.mark.skipif(sys.platform != "win32", reason="only there can Synapse type into the window")
def test_antigravity_is_told_to_join_once_it_listens(make, windows):  # noqa: F811
    log = "loaded 1 named hooks\nExperiments refreshed after login\nloaded 0 named hooks\n"
    assert not antigravity.listens(log), "you have not said yet that you trust the folder"
    assert antigravity.listens(log + "loaded 1 named hooks\n")
    w = make(github=False)
    Connector(w.root, w.data).connect(["antigravity"])
    code = w.call("open", cli="antigravity", effort="low")["agents"][0]
    w.until(lambda: not w.state.agents[code].opening)
    w.ready(w.add("Make one.txt"))
    w.call("effort", agents=[code], level="high")
    w.ready(w.add("Make two.txt"))
    assert w.state.agents[code].level == "high", "it came back by itself, in the same window"


@pytest.mark.skipif(sys.platform != "win32", reason="only there can Synapse type into the window")
def test_a_question_is_never_answered_by_typing(tmp_path):
    asks = "import msvcrt, pathlib, sys\nwhile (c := msvcrt.getwch()) != '\\r': pass\npathlib.Path(sys.argv[1]).write_text('yes')"
    pid = processes.open_terminal([sys.executable, "-c", asks, str(tmp_path / "answered")], tmp_path, dict(os.environ), "question", tmp_path / "window")
    try:
        assert not processes.type_into(pid, "synapse join x-1234"), "the line cannot be seen, so there is no Enter"
        assert processes.running(pid) and not (tmp_path / "answered").exists()
    finally:
        processes.end(pid)


def test_only_real_children_are_ended(monkeypatch):
    """100 has the number that the parent of 300 had long ago."""
    table = {100: (1, "agent.exe"), 200: (100, "node.exe"), 210: (200, "git.exe"), 220: (100, "conhost.exe"), 300: (100, "yours.exe"), 310: (300, "yours.exe")}
    births = {100: 5000.0, 200: 5001.0, 210: 5009.0, 220: 5000.5, 300: 1000.0, 310: 6000.0}
    monkeypatch.setattr(processes, "_table", lambda: table)
    monkeypatch.setattr(processes, "born", births.get)
    assert sorted(processes.family(100)) == [100, 200, 210, 220]
    assert sorted(processes.family(100, leave=("conhost.exe",))) == [100, 200, 210]
