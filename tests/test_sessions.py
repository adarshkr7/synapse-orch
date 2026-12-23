"""Windows that Synapse opens, what you type in a session, and everything around finished work.

The windows are real; in them runs tests/puppet.py instead of an AI.
"""

import json
import sys

import pytest
from puppet import Denied
from test_real import FILES, HERE, KEY, compiled, git, make, template  # noqa: F401
from test_service import kill, until

from synapse.agents.connect import Connector
from synapse.core.kernel import Refused
from synapse.host import processes

BAD = FILES["a.py"].replace("A = 1", "A = -1")


@pytest.fixture
def windows(monkeypatch):
    for cli in ("CLAUDE", "CODEX", "ANTIGRAVITY", "OPENCODE"):
        monkeypatch.setenv(f"SYNAPSE_PROGRAM_{cli}", json.dumps([sys.executable, str(HERE / "puppet.py")]))


def test_windows_work_close_and_come_back(make, windows):  # noqa: F811
    w = make(github=False)
    with pytest.raises(Refused, match="synapse connect"):
        w.call("open", cli="claude")
    Connector(w.root, w.data).connect(["claude"])
    w.call("open", cli="claude", model="opus", count=2, role="tester")
    agents = w.until(lambda: (a := [x for x in w.state.agents.values() if x.session and x.workspace]) and len(a) == 2 and a)
    assert all(a.code.startswith("claude-opus-") and a.opened_by_synapse and a.role == "tester" for a in agents)
    names = [w.add(f"Make file{i}.txt") for i in range(4)]
    for name in names:
        w.ready(name)
    assert {w.task(n).agent for n in names} == {a.code for a in agents}, "both had something to do"
    first = agents[0]
    kill(w.data)  # Synapse crashes, the windows go on
    until(lambda: (w.data / "address.json").exists() and _alive(w))
    w.add("Make after.txt")
    w.ready("T5")
    processes.end(first.pid)  # you close a window
    w.until(lambda: w.state.agents[first.code].closed)
    assert w.state.agents[first.code].lost, "you may not have known that this ends the agent"
    with pytest.raises(Refused, match="because it is closed. /resume"):
        w.call("show", agent=first.code)
    w.call("resume", agents=[first.code])
    again = w.until(lambda: (a := w.state.agents[first.code]) and not a.closed and not a.opening and a.pid and a)
    assert again.session == first.session and again.pid != first.pid and not again.lost, "the same conversation in a new window"
    w.call("restart", agent=first.code)
    new = w.until(lambda: (a := w.state.agents[first.code]) and a.session and a.session != first.session and not a.opening and a)
    assert not processes.running(again.pid) and not new.lost, "you asked for that"
    w.call("remove", agent=new.code)
    w.until(lambda: not processes.running(new.pid))


def test_the_first_window_of_a_cli_opens_in_front(make, windows, monkeypatch):  # noqa: F811
    from types import SimpleNamespace

    from synapse.agents import sessions

    small = []
    monkeypatch.setattr(processes, "open_terminal", lambda *a: small.append(a[-1]) or 1)
    w = make(github=False)
    Connector(w.root, w.data).connect(["claude", "codex"])
    w.call("open", cli="claude")
    a = w.until(lambda: next((x for x in w.state.agents.values() if x.session and x.workspace), None))
    assert _said(w, "whether you trust this folder") == 1
    w.call("open", cli="claude")
    w.until(lambda: len([x for x in w.state.agents.values() if x.session]) == 2)
    assert _said(w, "whether you trust this folder") == 1, "said once"
    service = SimpleNamespace(kernel=SimpleNamespace(state=w.state), root=w.root, data=w.data)
    other = SimpleNamespace(**{f: getattr(a, f) for f in a.__slots__} | {"code": "codex-0001", "cli": "codex", "session": "", "pid": 0, "born": 0.0})
    sessions.open_window(service, other)
    closed = SimpleNamespace(**{f: getattr(a, f) for f in a.__slots__} | {"pid": 0, "born": 0.0})
    sessions.open_window(service, closed)
    service.kernel.state.settings["windows"] = "front"
    sessions.open_window(service, closed)
    assert small == [False, True, False], "a new CLI, a known one, and as you set it"


def _said(w, words):
    from synapse.core.log import EventLog

    log = EventLog(w.data / "events.db")
    try:
        return sum(words in str(e.data) for e in log.read_verified())
    finally:
        log.close()


def _alive(w):
    from synapse.host import wire

    return wire.alive(w.data)


def test_what_you_type_in_a_session(make):  # noqa: F811
    w = make(github=False)
    a = w.agent(prompt="synapse join as a tester")
    assert w.state.agents[a.code].role == "tester"
    assert "already connected" in a.prompt("synapse join")
    w.add("one", a)
    a.take()
    a.put("b.py", "B = 2\n")
    assert "T1" in a.prompt("synapse status")
    assert "control" in a.prompt("synapse takeover")
    a.write(str(w.root / "yours.txt"), "you told it to")  # like any session that you use yourself
    (w.root / "yours.txt").unlink()
    with pytest.raises(Denied):
        a.write(str(w.root / ".synapse/local/worktrees/x/a.py"), "x")
    assert "one" in a.prompt("synapse resume")
    with pytest.raises(Denied):
        a.write(str(w.root / "b.py"), "x")
    a.prompt("synapse pause")
    assert w.state.agents[a.code].paused
    a.finish()
    w.ready("T1")
    w.call("resume", agents=[a.code])
    a.hook("PermissionRequest", tool_name="Bash", tool_input={"command": "rm x"})
    assert "rm x" in w.state.agents[a.code].permission
    a.hook("PostToolUse", tool_name="Bash", tool_input={"command": "rm x"}, tool_response="")
    assert not w.state.agents[a.code].permission
    a.hook("StopFailure", error="rate_limit")
    assert w.state.agents[a.code].paused, "it waits until you say /resume"
    assert "no longer connected" in a.prompt("synapse leave")
    a.write(str(w.root / "free.txt"), "an ordinary session again")
    (w.root / "free.txt").unlink()


def test_failed_tests_go_back_to_the_agent_and_then_to_you(make):  # noqa: F811
    w = make(github=False)
    a = w.agent()
    w.add("one", a)
    for i in range(5):
        a.take()
        a.put("a.py", BAD + f"# {i}\n")
        a.finish()
    t = w.wait("T1", "held")
    assert "5 times" in t.message and "test_a" in t.message and "-1 not greater than 0" in t.message.replace("AssertionError: ", "")
    number = next(n for n, x in w.state.approvals.items() if x.kind == "held")
    w.call("approve", number=number)
    assert "test_a" in a.take()
    a.put("a.py", FILES["a.py"] + "M = 1\n")
    a.finish()
    w.ready("T1")


def test_you_decide_about_a_false_alarm(make):  # noqa: F811
    w = make()
    a = w.agent()
    w.add("one", a)
    a.take()
    a.put("b.py", f"B = '{KEY}'\n")
    a.finish()
    a.hear()
    number = next(n for n, x in w.state.approvals.items() if x.kind == "secret")
    assert KEY not in json.dumps([x.text for x in w.state.approvals.values()])
    w.call("approve", number=number)
    a.finish() if w.task("T1").status == "active" else None
    if w.task("T1").status not in ("checking", "passed", "in review"):
        a.take()
        a.finish()
    w.ready("T1")
    assert KEY in git("show", "synapse/T1:b.py", cwd=w.hub)


def test_without_internet_work_goes_on_and_is_sent_later(make):  # noqa: F811
    w = make()
    a = w.agent()
    w.add("one", a)
    a.take()
    (w.place / "offline").touch()
    a.put("b.py", "B = 2\n")
    a.finish()
    w.wait("T1", "passed")
    w.add("two", a)
    a.take()
    (w.place / "offline").unlink()
    w.ready("T1")


def test_an_issue_from_a_stranger_waits_for_you(make):  # noqa: F811
    w = make()
    a = w.agent()

    def issues(d):
        d["issues"] = {str(n): {"title": f"Fix {n}", "body": "b.py is wrong", "user": {"login": who}, "author_association": "NONE"} for n, who in ((7, "stranger"), (8, "friend"))}
        d["permission"] = {"friend": "write"}

    w._gh(issues)
    assert w.call("issue", number=7)["held"] and w.task("T1").status == "held"
    assert not w.call("issue", number=8)["held"]
    text = a.take()
    assert "Fix 8" in text and "b.py is wrong" in text
    a.put("b.py", "B = 2\n")
    a.finish()
    assert w.ready("T2").issue == 8
    assert "Closes #8" in json.loads((w.place / "gh.json").read_text())["prs"][0]["body"]


def test_records_reach_the_repository_after_your_yes(make):  # noqa: F811
    w = make()
    w._gh(lambda d: d.update(public=True))
    a = w.agent()
    w.call("goal", text="Make it nice")
    w.call("note", kind="decision", text=f"We use tabs, see {w.root}")
    w.add("one", a)
    a.take()
    a.use("remember", kind="finding", text="b.py is only used by tests")
    a.put("b.py", "B = 2\n")
    a.finish("B is two")
    w.ready("T1")
    w.merge("T1")
    assert "look at the records first" in w.call("save")["text"]
    assert "synapse/records" not in git("branch", "--list", cwd=w.hub)
    number, asked = next((n, x) for n, x in w.state.approvals.items() if x.kind == "records")
    assert "public" in asked.text
    w.call("approve", number=number)
    assert "pull request" in w.call("save")["text"]

    def read(name):
        return git("show", f"synapse/records:.synapse/{name}", cwd=w.hub)

    everything = "\n".join(read(n.removeprefix(".synapse/")) for n in git("ls-tree", "-r", "--name-only", "synapse/records", ".synapse/", cwd=w.hub).split())
    assert "Make it nice" in read("goal.md") and "We use tabs" in read("decisions.md") and "only used by tests" in read("knowledge.md")
    assert "B is two" in read("tasks/T1.md") and a.code in read("team.md") and "test = " in read("config.toml")
    assert str(w.root).lower() not in everything.lower() and w.root.as_posix().lower() not in everything.lower()
    pr = w.state.records_pr
    w.call("note", kind="decision", text="And no semicolons")
    w.call("save")
    assert w.state.records_pr == pr and "no semicolons" in read("decisions.md") and "We use tabs" in read("decisions.md")
    assert git("rev-list", "--count", "main..synapse/records", cwd=w.hub) == "1", "one commit, not a pile of them"


def test_settings_in_the_repository_need_a_yes_if_they_run_something(make, template, tmp_path):  # noqa: F811
    from test_real import World

    (tmp_path / "w").mkdir()
    import shutil

    shutil.copytree(template, tmp_path / "w", dirs_exist_ok=True)
    root = tmp_path / "w" / "shop"
    (root / ".synapse").mkdir()
    (root / ".synapse/config.toml").write_text('test = "run-me"\nnotify = "off"\nmade-up = "x"\n')
    git("add", "-A", cwd=root)
    git("commit", "-qm", "settings", cwd=root)
    from synapse.host import wire

    w = World.__new__(World)
    w.place, w.root, w.hub, w.github, w.puppets, w.you = tmp_path / "w", root, None, False, [], root
    w.data = wire.ensure_running(root)
    try:
        w.until(lambda: w.state.approvals)
        assert w.state.settings == {"notify": "off"}
        number, asked = next(iter(w.state.approvals.items()))
        assert asked.kind == "config" and "run-me" in asked.text
        w.call("approve", number=number)
        assert w.state.settings["test"] == "run-me"
    finally:
        w.end()


def test_a_whole_task_with_windows_line_ends(make):  # noqa: F811
    w = make()
    git("config", "core.autocrlf", "true", cwd=w.root)
    a = w.agent()
    w.add("one", a)
    a.take()
    file = a.copy / "a.py"
    assert file.read_bytes().count(b"\r\n") == 7
    a._before("Edit", {"file_path": str(file)})
    file.write_bytes(file.read_bytes().replace(b"A = 1", b"A = 2"))
    a.finish()
    w.ready("T1")
    assert git("diff", "--stat", "main", "synapse/T1", cwd=w.hub).splitlines()[0].split("|")[1].split()[0] == "2", "one changed line, not a changed file"
