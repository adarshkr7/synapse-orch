"""Connecting CLIs to a project and taking it back, and the small program that every hook runs."""

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest
from puppet import QUIET
from test_real import HERE, compiled, git, make, template  # noqa: F401
from test_service import kill, until

from synapse.agents import tool
from synapse.agents.connect import Connector, helper
from synapse.host import places, processes, wire


@pytest.fixture
def project(tmp_path, monkeypatch, compiled):  # noqa: F811
    """A repository in a folder with a space, and a home folder of its own."""
    home, root = tmp_path / "my home", tmp_path / "my shop"
    (home / ".claude").mkdir(parents=True)
    root.mkdir()
    for name in ("USERPROFILE", "HOME"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.setenv("SYNAPSE_HOME", str(home / ".synapse"))
    for cli in ("CLAUDE", "CODEX", "ANTIGRAVITY", "OPENCODE"):
        monkeypatch.setenv(f"SYNAPSE_PROGRAM_{cli}", json.dumps([sys.executable, str(HERE / "puppet.py")]))
    git("init", "-q", "-b", "main", root, cwd=tmp_path)
    (root / "a.py").write_text("A = 1\n")
    git("add", "-A", cwd=root)
    git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "base", cwd=root)
    return root


ALL = ["claude", "codex", "antigravity", "opencode"]


def files(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file() and ".git/" not in p.as_posix()}


def test_connect_and_back_again_leaves_nothing_behind(project):
    data = places.data_folder(project)
    exclude = project / ".git/info/exclude"
    before, ignored = files(project), exclude.read_text().rstrip()
    said = Connector(project, data).connect(ALL)
    assert all("is connected" in s for s in said), said
    assert git("status", "--porcelain", cwd=project) == "", "git must not see the new files"
    hooks = json.loads((project / ".claude/settings.local.json").read_text())
    assert hooks["permissions"]["allow"] == ["mcp__synapse"] and set(hooks["hooks"]) >= {"PreToolUse", "Stop", "SessionStart"}
    assert hooks["hooks"]["PreToolUse"][0]["hooks"][0]["onFailure"] == "block"
    assert "default_tools_approval_mode" in (project / ".codex/config.toml").read_text()
    assert "synapse" in json.loads((project / ".agents/mcp_config.json").read_text())["mcpServers"]
    Connector(project, data).connect(ALL)  # a second time changes nothing
    assert len(json.loads((project / ".claude/settings.local.json").read_text())["hooks"]["Stop"]) == 1
    assert Connector(project, data).connected == ALL
    assert len(Connector(project, data).disconnect()) == 4
    assert files(project) == before and exclude.read_text().rstrip() == ignored
    calls = [json.loads(x)[:2] for x in (places.home() / "mcp.txt").read_text().splitlines()]
    assert calls[-1] == ["remove", "synapse"]


def test_new_tools_reach_antigravity_after_an_update(project):
    """Its list of tools is a copy. What you added to the file stays."""
    data = places.data_folder(project)
    Connector(project, data).connect(["antigravity"])
    path = project / ".agents/mcp_config.json"
    old = json.loads(path.read_text())
    everything = old["mcpServers"]["synapse"]["tools"]
    assert {"plan", "reply", "finding", "verdict", "lesson"} <= set(everything)
    old["mcpServers"]["synapse"]["tools"] = {"accept": {"eager": True}}
    old["mcpServers"]["other"] = {"command": "x"}
    path.write_text(json.dumps(old))
    Connector(project, data).refresh()
    new = json.loads(path.read_text())["mcpServers"]
    assert new["synapse"]["tools"] == everything and new["other"] == {"command": "x"}


def test_your_own_settings_stay(project):
    data = places.data_folder(project)
    mine = {
        ".claude/settings.local.json": {"model": "opus", "permissions": {"allow": ["Bash(ls:*)"]}, "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "say done"}]}]}},
        ".codex/hooks.json": {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "say é"}]}]}},
        ".agents/mcp_config.json": {"mcpServers": {"other": {"command": "x"}}},
    }
    for name, content in mine.items():
        (project / name).parent.mkdir(exist_ok=True)
        (project / name).write_text(json.dumps(content), encoding="utf-8")
    (project / ".codex/config.toml").write_text('model = "x"\n\n[mcp_servers.other]\ncommand = "y"\n', encoding="utf-8")
    Connector(project, data).connect(ALL)
    assert len(json.loads((project / ".claude/settings.local.json").read_text())["hooks"]["Stop"]) == 2
    Connector(project, data).disconnect()
    for name, content in mine.items():
        assert json.loads((project / name).read_text(encoding="utf-8")) == content, name
    assert (project / ".codex/config.toml").read_text() == 'model = "x"\n\n[mcp_servers.other]\ncommand = "y"\n'


def test_files_shared_with_others_are_not_touched(project):
    (project / ".codex").mkdir()
    (project / ".codex/hooks.json").write_text("{}")
    git("add", "-A", cwd=project)
    git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "shared", cwd=project)
    connector = Connector(project, places.data_folder(project))
    connector.connect(["codex"])
    assert (project / ".codex/hooks.json").read_text() == "{}"
    assert "PreToolUse" in (Path.home() / ".codex/hooks.json").read_text()
    connector.disconnect()
    assert not (Path.home() / ".codex/hooks.json").exists()


def test_a_broken_settings_file_is_left_alone(project):
    (project / ".claude").mkdir()
    (project / ".claude/settings.local.json").write_text("{ oops")
    connector = Connector(project, places.data_folder(project))
    said = connector.connect(["claude", "codex"])
    assert "not valid JSON" in said[0] and "is connected" in said[1]
    assert (project / ".claude/settings.local.json").read_text() == "{ oops" and connector.connected == ["codex"]


def hook_command(project, cli, event):
    """Run a hook the way the CLI does it, from the file it reads."""
    if cli == "claude":
        entry = json.loads((project / ".claude/settings.local.json").read_text())["hooks"][event][0]["hooks"][0]
        return [entry["command"], *entry["args"]]
    if cli == "codex":
        entry = json.loads((project / ".codex/hooks.json").read_text())["hooks"][event][0]["hooks"][0]
    else:
        entry = next(iter(json.loads((project / ".agents/hooks.json").read_text()).values()))[event][0]
    return ["cmd", "/c", entry["command"]] if os.name == "nt" else ["sh", "-c", entry["command"]]


@pytest.mark.parametrize("quick", [True, False], ids=["quick", "python"])
@pytest.mark.parametrize("cli", ALL[:3])  # OpenCode runs no command
def test_the_written_command_runs_in_the_shell_of_that_cli(project, cli, quick, monkeypatch):
    if not quick:
        monkeypatch.setenv("SYNAPSE_SLOW_HELPER", "1")
    data = places.data_folder(project)
    Connector(project, data).connect([cli])
    event = "PreInvocation" if cli == "antigravity" else "UserPromptSubmit"
    raw = {"session_id": "s1", "conversationId": "s1", "prompt": "synapse status", "lastUserInput": "synapse status", "invocationNum": 0, "cwd": str(project)}
    wire.ensure_running(project)
    try:
        done = subprocess.run(hook_command(project, cli, event), input=json.dumps(raw).encode(), capture_output=True, cwd=project, **QUIET)
        assert b"not connected to Synapse" in done.stdout, (done.stdout, done.stderr)
    finally:
        wire.call(data, "shut_down")
        until(lambda: not (data / "address.json").exists())


# ---- the helper -----------------------------------------------------------------------------------------


@pytest.fixture(params=["quick", "python"])
def kind(request, monkeypatch):
    if request.param == "python":
        monkeypatch.setenv("SYNAPSE_SLOW_HELPER", "1")
    elif len(helper()) > 1:
        pytest.skip("there is no C compiler here")
    monkeypatch.setenv("SYNAPSE_WAIT", "6")


def call(data, cli, event, raw):
    begin = time.monotonic()
    done = subprocess.run([*helper(), str(data), cli, event], input=json.dumps(raw).encode(), capture_output=True, timeout=60, **QUIET)
    assert done.returncode == 0, done.stderr
    return done.stdout.decode(), time.monotonic() - begin


def test_sessions_that_did_not_join_are_left_alone(tmp_path, kind):
    (tmp_path / "sessions").mkdir()
    raw = {"session_id": "abc", "tool_name": "Bash", "tool_input": {"command": "ls"}}
    out, took = call(tmp_path, "claude", "PreToolUse", raw)
    assert out == "" and took < 3
    (tmp_path / "sessions" / "abc").touch()
    # A field with the same name inside a tool's arguments must not hide a session that did join.
    tricky = {"tool_input": {"session_id": "nobody", "x": 'a "session_id": "nobody" b\\'}, "note": 'say "hi" }', "session_id": "abc", "tool_name": "Bash"}
    out, _ = call(tmp_path, "claude", "PreToolUse", tricky)
    assert json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "deny", "nothing may be changed while Synapse cannot be reached"
    assert call(tmp_path, "claude", "Stop", {"session_id": "abc"})[0] == ""


def test_the_helper_starts_synapse_again_after_a_crash(make, kind):  # noqa: F811
    w = make()
    a = w.agent()
    w.add("one", a)
    a.take()
    kill(w.data)
    a.put("b.py", "B = 2\n")
    assert wire.alive(w.data) and w.task("T1").status == "active"
    a.finish()
    w.ready("T1")
    kill(w.data)  # while it is waiting for work
    until(lambda: wire.alive(w.data))
    w.add("two", a)
    assert "two" in a.take()


def test_large_input_and_any_characters(make, kind):  # noqa: F811
    w = make()
    a = w.agent()
    w.add("Schreibe größere Prüfungen 日本語 \"quoted\" \\ back", a)
    assert '日本語 "quoted" \\ back' in a.take()
    a.put("big.txt", "é" * 700_000)
    a.use("finish", summary="grün ✓")
    assert w.wait("T1", "in review", "passed", "checking").summary == "grün ✓"


def test_a_window_that_was_cleared_goes_on(make, kind):  # noqa: F811
    """/clear gives the window a new session. Synapse recognises the window."""
    w = make()
    a = w.agent()
    w.add("one", a)
    a.take()
    code, a.session = a.code, "a-new-one"
    out = a.hook("SessionStart", source="clear")
    assert code in json.dumps(out) and w.state.agents[code].session == "a-new-one"
    a.put("b.py", "B = 2\n")
    a.use("finish", summary="x")
    assert not a.failed


def test_the_tools_find_their_agent_by_the_window(make):  # noqa: F811
    w = make()
    a = w.agent()
    assert processes.running(w.state.agents[a.code].pid)
    w.add("one", a)
    a.take()
    a.use("ask", question="Which colour?")
    assert not a.failed and w.state.approvals[1].text.endswith("Which colour?")


def test_only_exactly_one_tool_call_is_let_through(tmp_path):
    start = tool._start(tmp_path)
    fine = ("accept code=ab12 files=a.py,src/b.py done_when='it works, really'", "finish summary='Added it. All 3 tests pass (ok)'", 'report text="half way"', "lock files=a.py")
    for good in fine:
        assert tool.is_call(f"{start} {good}", tmp_path), good
    bad = ("finish summary='x'; rm b", "finish summary='x' && y", "finish summary='x' | y", "finish summary=$(y)", "finish summary=\"$(y)\"", "finish summary='x' > b.py",
           "finish summary='x'\ny", "finish summary='a & b'", "finish summary=`y`", "approve number=1", "finish summary='x", "finish summary=(y)")  # fmt: skip
    for one in bad:
        assert not tool.is_call(f"{start} {one}", tmp_path), one
    assert not tool.is_call(f"y; {start} finish summary='x'", tmp_path) and not tool.is_call(f"{start}x finish summary='x'", tmp_path)


def test_a_whole_task_with_tools_run_as_commands(make):  # noqa: F811
    w = make(github=False)
    a = w.agent("antigravity")
    w.add("Write b", a)
    text = a.hear()
    line = next(x for x in text.splitlines() if " accept code=" in x)

    def run(command):
        out = a.hook("PreToolUse", toolCall={"id": "1", "name": "run_command", "args": {"CommandLine": command, "Cwd": str(w.root)}})
        assert out == {"decision": "auto_approve"}, out
        shell = ["powershell", "-NoProfile", "-Command", command] if os.name == "nt" else ["sh", "-c", command]
        return subprocess.run(shell, capture_output=True, text=True, encoding="utf-8", cwd=w.root, **QUIET).stdout

    code = re.search(r"with code (\w+)", text)[1]
    assert a.copy.as_posix() in run(line.replace("code=CODE", f"code={code}").replace("a.py,b.py", "b.py"))
    assert w.state.locks["b.py"].agent == a.code
    a.put("b.py", "B = 2\n")
    run(line.split(" accept ")[0] + " finish summary='B is two, as you wanted'")
    a.end()
    assert w.ready("T1").summary == "B is two, as you wanted"
