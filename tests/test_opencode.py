"""What is different with OpenCode: a plugin instead of hooks, sessions that are never held, and sub-agents with sessions of their own.

The real plugin runs here, inside a stand-in for OpenCode (opencode.mjs).
"""

import json
import shutil
import sys
import time

import pytest
from puppet import Denied, OpenCode
from test_real import HERE, compiled, git, make, template  # noqa: F401
from test_service import kill, until

from synapse.agents.adapters import opencode
from synapse.agents.connect import Connector, doctor
from synapse.agents.signals import EDIT, OTHER, OWN, READ
from synapse.core.kernel import Refused
from synapse.host import processes, wire

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="the stand-in for OpenCode needs Node")
local = pytest.mark.parametrize("make", [False], indirect=True, ids=["local"])


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setenv("SYNAPSE_PROGRAM_OPENCODE", json.dumps([sys.executable, str(HERE / "puppet.py")]))


@local
def test_what_you_type(make):  # noqa: F811
    w = make()
    a = w.agent("opencode", prompt="synapse join as a tester")
    me = w.state.agents[a.code]
    assert me.role == "tester" and me.model == "opencode/big-pickle" and a.code.startswith("opencode-big-")
    assert "already connected" in a.prompt("synapse join") and "dealt with it" in a.prompt("synapse status")
    a.end()
    w.until(lambda: not w.state.agents[a.code].with_you)
    assert a.prompt("What does a.py do?") == "" and w.state.agents[a.code].with_you, "nothing is added to an ordinary question"
    w.add("one", a)
    time.sleep(0.5)
    a.end()
    assert "one" in a.take() and a.headings == ["Synapse: T1 one"], "it is offered after your question"
    assert "control" in a.prompt("synapse takeover")
    a.write(str(w.root / "yours.txt"), "you told it to")
    (w.root / "yours.txt").unlink()
    assert "one" in a.prompt("synapse resume")
    with pytest.raises(Denied, match="not your copy"):
        a.write(str(w.root / "b.py"), "x")
    assert "no longer connected" in a.prompt("synapse leave")
    a.write(str(w.root / "free.txt"), "an ordinary session again")
    (w.root / "free.txt").unlink()


@local
def test_sub_agents_and_code_mode_are_checked_too(make):  # noqa: F811
    w = make()
    a = w.agent("opencode")
    own = [f"synapse_{t}" for t in ("accept", "finish", "lock")]
    assert set(own) < set(a.say("tools")["tools"])
    a.say("child", id="ses_child")
    a.say("child", id="ses_grandchild")
    assert a.say("tools", session="ses_child")["tools"] == ["read"], "only the session itself accepts and finishes tasks"
    assert a.say("use", name="finish", input={"summary": "x"}, session="ses_child")["failed"]
    w.add("one", a)
    a.take(["b.py"])
    with pytest.raises(Denied, match="not your copy"):
        a._before("write", {"path": "b.py"}, session="ses_child")
    a._before("edit", {"path": str(a.copy / "b.py")}, session="ses_child")
    assert w.state.locks["b.py"].agent == a.code
    for name in ("opencode_session_move", "opencode_worktree_create", "opencode_worktree_remove"):
        with pytest.raises(Denied, match="git worktree"):
            a._before(name, {"directory": "x"})
    a._before("shell", {"command": "python x.py", "workdir": str(a.copy)})
    with pytest.raises(Denied, match="Start the command"):
        a._before("shell", {"command": "python x.py"})
    with pytest.raises(Denied, match="belongs to Synapse"):
        a._before("patch", {"patchText": f"*** Begin Patch\n*** Update File: {w.data / 'address.json'}\n*** End Patch"})


@local
def test_it_goes_on_after_a_crash_and_refuses_everything_without_synapse(make, monkeypatch):  # noqa: F811
    monkeypatch.setenv("SYNAPSE_WAIT", "4")
    w = make()
    a = w.agent("opencode")
    w.add("one", a)
    a.take()
    kill(w.data)
    a.put("b.py", "B = 2\n")
    assert wire.alive(w.data) and w.task("T1").status == "active"
    kill(w.data)
    said = a.use("report", text="half")
    assert not a.failed, said
    a.finish()
    w.ready("T1")
    kill(w.data)  # while it is waiting for work
    until(lambda: wire.alive(w.data))
    w.add("two", a)
    assert "two" in a.take()
    kill(w.data)
    how = w.data / "start.json"
    kept = how.read_text()
    how.write_text("{}")
    with pytest.raises(Denied, match="not answering"):
        a.write("b.py", "B = 3\n")
    how.write_text(kept)
    a.put("b.py", "B = 3\n")


def test_a_session_that_did_not_join_is_left_alone(tmp_path):
    (tmp_path / "sessions").mkdir()
    a = OpenCode(tmp_path, tmp_path, prompt="Hello")
    try:
        assert a.said == "" and a.say("tools")["tools"] == ["read"]
        begin = time.monotonic()
        a._before("write", {"path": "x"})
        assert a._after("write", {"path": "x"}) == "" and a.say("permission", action="edit", resources=["x"])["effect"] == "ask"
        assert time.monotonic() - begin < 1
    finally:
        a.close()


@local
def test_opencode_loads_its_plugins_again(make):  # noqa: F811
    w = make()
    a = w.agent("opencode")
    a.end()
    until(lambda: _listens(w, a))
    a.tell("load")
    w.add("one", a)
    found = [a.answer(), a.answer()]  # that of "load", and the task for which it was waiting
    assert "one" in next(x["text"] for x in found if "text" in x)


def _listens(w, a):
    return w.call("resume", agents=[a.code])["asleep"] == []


@local
def test_failures_limits_and_a_shorter_conversation(make):  # noqa: F811
    w = make()
    a = w.agent("opencode")
    w.add("one", a)
    a.take()
    assert "one" in a.say("compact")["text"], "it is told again what it was doing"
    a.say("fail", type="provider.transport", message="connection reset")
    a.tell("hear")
    assert "still yours" in a.answer()["text"], "a hiccup does not end the task"
    a.say("fail", type="provider.rate-limit", message="Free usage limit reached", status=429)
    w.until(lambda: w.state.agents[a.code].paused)
    assert w.task("T1").status == "queued"
    a.tell("hear")
    w.call("resume", agents=[a.code])
    assert "one" in a.answer()["text"], "it goes on by itself after /resume"


@local
def test_permission_questions(make):  # noqa: F811
    w = make()
    a = w.agent("opencode")
    w.add("one", a)
    a.take()
    assert a.say("permission", action="shell", resources=["rm x"])["effect"] == "ask"
    assert w.state.agents[a.code].permission == "shell rm x"
    a._after("shell", {"command": "rm x"})
    assert not w.state.agents[a.code].permission
    a.say("permission", action="question", resources=["*"], effect="allow")
    assert "question" in w.state.agents[a.code].permission
    w.call("config", name="edits", value="allow")
    assert a.say("permission", action="edit", resources=["b.py"])["effect"] == "ask", "a session that you opened keeps its own rules"


@local
def test_windows_and_models(make, fake):  # noqa: F811
    w = make()
    assert "is connected" in Connector(w.root, w.data).connect(["opencode"])[0]
    with pytest.raises(Refused, match="could be anthropic/claude-sonnet-5-5, openrouter"):
        w.call("open", cli="opencode", model="claude-sonnet-5-5")
    with pytest.raises(Refused, match="no model called gpt-9"):
        w.call("open", cli="opencode", model="gpt-9")
    w.call("open", cli="oc", model="haiku")
    a = w.until(lambda: next((x for x in w.state.agents.values() if x.session and x.workspace), None))
    assert a.code.startswith("opencode-claude-") and a.model == "anthropic/claude-haiku-5-5"
    w.add("Make one.txt")
    w.ready("T1")
    processes.end(a.pid)
    w.until(lambda: w.state.agents[a.code].closed)
    w.call("resume", agents=[a.code])
    again = w.until(lambda: (x := w.state.agents[a.code]) and not x.closed and not x.opening and x.pid and x)
    assert again.session == a.session and again.pid != a.pid
    w.add("Make two.txt")
    w.ready("T2")
    log = w.data / "opencode.log"
    assert not log.exists() or not log.stat().st_size, log.read_text()


@local
def test_connecting(make, fake, monkeypatch):  # noqa: F811
    w = make()
    connector = Connector(w.root, w.data)
    file = w.root / ".opencode/plugins/synapse.js"
    connector.connect(["opencode"])
    assert git("status", "--porcelain", cwd=w.root) == "" and "@@SETUP@@" not in file.read_text(encoding="utf-8")
    file.write_text("// from an older Synapse")
    Connector(w.root, w.data).refresh()
    assert "synapse_" in file.read_text(encoding="utf-8")
    assert (True, "OpenCode 9.9.9: connected") in doctor(w.root, w.data, {})
    connector.disconnect(["opencode"])
    assert not (w.root / ".opencode").exists()
    (w.root / ".opencode").mkdir()
    (w.root / ".opencode/opencode.json").write_text("{}")
    connector.connect(["opencode"])
    connector.disconnect(["opencode"])
    assert (w.root / ".opencode/opencode.json").exists() and not file.parent.exists()
    shutil.rmtree(w.root / ".opencode")
    monkeypatch.setattr(opencode, "_ask", lambda *args: "1.18.24")
    assert "opencode upgrade --major" in connector.connect(["opencode"])[0] and not file.exists()


def test_its_tools_in_our_words():
    def call(tool, **given):
        return opencode.read("Before", {"session": "s", "tool": tool, "input": given}).call

    assert call("synapse_finish").kind == OWN and call("grep", pattern="x").paths == ["."] and call("read", path="a").kind == READ
    moved = call("patch", patchText="*** Begin Patch\n*** Update File: a.py\n*** Move to: b.py\n@@\n*** Add File: c d.py\n*** End Patch")
    assert (moved.kind, moved.paths) == (EDIT, ["a.py", "b.py", "c d.py"])
    assert (call("my_server_save", file_path="x").kind, call("my_server_save", file_path="x").paths) == (OTHER, ["x"])
    assert opencode.read("Before", {"session": "s", "tool": "odd", "input": "just text"}).call.kind == OTHER
    for said, limit in (("model xyz not found", True), ("Invalid API key", True), ("Insufficient credits", True), ("socket hang up", False), ("The file model.py was not found", False)):
        assert bool(opencode.read("Failed", {"session": "s", "message": said})) == limit, said
