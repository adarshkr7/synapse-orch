"""The real background process, real git, the real helper and tools. Only the AI and GitHub are stand-ins.

The nine difficult situations from ARCHITECTURE.md are marked with their number.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from puppet import Denied, OpenCode, Puppet
from test_service import replay, until

from synapse.agents.connect import helper
from synapse.host import processes, wire

HERE = Path(__file__).parent
URL = "https://github.com/test/shop.git"
TEST = f'"{sys.executable}" -m unittest discover -s tests -q'
FILES = {
    "a.py": "A = 1\n\n\n\n\n\nZ = 26\n",
    "b.py": "B = 1\n",
    "tests/__init__.py": "",
    "tests/test_a.py": "import unittest, a\n\n\nclass T(unittest.TestCase):\n    def test_a(self): self.assertGreater(a.A, 0)\n",
    ".gitignore": "__pycache__/\n",
}
KEY = "AKIA" + "ABCDEFGHIJKLMNOP"


def git(*args, cwd, ok=True):
    done = subprocess.run(["git", *map(str, args)], cwd=cwd, capture_output=True, text=True, encoding="utf-8")
    assert not ok or done.returncode == 0, done.stderr
    return done.stdout.strip()


@pytest.fixture(scope="session")
def template(tmp_path_factory):
    """A project on "GitHub" with one commit, and your own second copy of it."""
    place = tmp_path_factory.mktemp("template")
    hub, root = place / "github.git", place / "shop"
    git("init", "-q", "--bare", "-b", "main", hub, cwd=place)
    git("init", "-q", "-b", "main", root, cwd=place)
    for name, text in FILES.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(text.encode())
    for key, text in (("user.name", "test"), ("user.email", "test@example.invalid"), ("core.autocrlf", "false")):
        git("config", key, text, cwd=root)
    git("add", "-A", cwd=root)
    git("commit", "-qm", "base", cwd=root)
    git("push", "-q", hub, "main", cwd=root)
    return place


class World:
    def __init__(self, place: Path, template: Path, github: bool, **settings: str) -> None:
        shutil.copytree(template, place, dirs_exist_ok=True)
        self.place, self.root, self.hub, self.github = place, place / "shop", place / "github.git", github
        self.you = self.root
        if github:
            git("config", "remote.origin.url", URL, cwd=self.root)
            git("config", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*", cwd=self.root)
            git("config", f"url.{self.hub.as_posix()}.insteadOf", URL, cwd=self.root)
            self.you = place / "you"
            git("clone", "-q", "-c", "core.autocrlf=false", "-c", "user.name=you", "-c", "user.email=you@example.invalid", self.hub, self.you, cwd=place)
        self.puppets: list[Puppet] = []
        self.data = wire.ensure_running(self.root)
        for name, text in {"test": TEST, "workflow": "direct", **settings}.items():
            self.call("config", name=name, value=text)

    def call(self, op, **args):
        return wire.call(self.data, op, **args)

    def agent(self, cli="claude", **more) -> Puppet:
        p = (OpenCode if cli == "opencode" else Puppet)(self.root, self.data, cli, **more)
        assert p.code, p.said
        self.puppets.append(p)
        self.until(lambda: self.state.agents[p.code].workspace)
        return p

    @property
    def state(self):
        return replay(self.data)

    def task(self, name):
        return self.state.tasks[name]

    def add(self, text, agent=None, **more) -> str:
        return self.call("add", text=text, agent=agent.code if agent else None, **more)["task"]

    def wait(self, name, *statuses, limit=40):
        def there():
            t = self.task(name)
            return t.status in statuses and t

        try:
            return self.until(there, limit)
        except TimeoutError:
            t = self.task(name)
            raise AssertionError(f"{name} is {t.status}, expected {statuses}: {t.message}") from None

    def until(self, condition, limit=30):
        """Like ``until``, but an error in the background process ends it at once."""
        end = time.monotonic() + limit
        while time.monotonic() < end:
            if result := condition():
                return result
            log = (self.data / "service.log").read_text(encoding="utf-8", errors="replace")
            assert "Traceback" not in log, log[-3000:]
            time.sleep(0.05)
        raise TimeoutError

    def ready(self, name):
        """Finished, and waiting for you."""
        return self.until(lambda: (t := self.wait(name, "in review")).pushed == t.head and t, 30)

    # ---- you ------------------------------------------------------------------------------

    def _gh(self, change):
        path = self.place / "gh.json"
        for _ in range(50):
            try:
                data = json.loads(path.read_text()) if path.exists() else {"prs": [], "issues": {}, "public": False, "permission": {}, "log": []}
                change(data)
                path.write_text(json.dumps(data))
                return data
            except (PermissionError, ValueError):
                time.sleep(0.05)
        raise AssertionError("the stand-in for GitHub is busy")

    def push(self, name, text):
        git("pull", "-q", cwd=self.you) if self.github else None
        (self.you / name).write_bytes(text.encode())
        git("add", name, cwd=self.you)
        git("commit", "-qm", f"you: {name}", cwd=self.you)
        git("push", "-q", cwd=self.you) if self.github else None

    def merge(self, name, wait=True):
        """Squash merge, which replaces the commits."""
        branch = f"synapse/{name}"
        if self.github:
            git("fetch", "-q", cwd=self.you)
            git("pull", "-q", cwd=self.you)
        git("merge", "--squash", f"origin/{branch}" if self.github else branch, cwd=self.you)
        git("commit", "-qm", name, cwd=self.you)
        if self.github:
            git("push", "-q", cwd=self.you)
            self._gh(lambda d: [p.update(state="MERGED") for p in d["prs"] if p["headRefName"] == branch and p["state"] == "OPEN"])
        if wait:
            self.wait(name, "done")

    def close(self, name):
        self._gh(lambda d: [p.update(state="CLOSED") for p in d["prs"] if p["headRefName"] == f"synapse/{name}"]) if self.github else self.call("cancel", task=name)
        self.wait(name, "cancelled")

    def main(self, name):
        return git("show", f"main:{name}", cwd=self.hub if self.github else self.root)

    def end(self):
        for p in self.puppets:
            p.close()
        pids = [a.pid for a in self.state.agents.values() if a.opened_by_synapse]
        clean = git("status", "--porcelain", cwd=self.root)
        if wire.alive(self.data):
            self.call("shut_down")
        until(lambda: not (self.data / "address.json").exists() or not wire.alive(self.data))
        assert not [p for p in pids if processes.running(p)], "sessions were left running"
        assert clean == "", f"your own folder was changed: {clean}"


@pytest.fixture(scope="session")
def compiled(tmp_path_factory):
    """The helper, compiled once instead of once per test."""
    home = tmp_path_factory.mktemp("compiled")
    before, os.environ["SYNAPSE_HOME"] = os.environ["SYNAPSE_HOME"], str(home)
    helper()
    os.environ["SYNAPSE_HOME"] = before
    return home / "bin"


@pytest.fixture(params=[True], ids=["github"])
def make(tmp_path, template, compiled, monkeypatch, request):
    monkeypatch.setenv("SYNAPSE_HOME", str(tmp_path / "home"))
    if compiled.exists():
        shutil.copytree(compiled, tmp_path / "home" / "bin")
    monkeypatch.setenv("SYNAPSE_QUIET", "1")
    monkeypatch.setenv("SYNAPSE_POLL", "0.4")
    monkeypatch.setenv("SYNAPSE_RECORDS", "1e9")
    monkeypatch.setenv("SYNAPSE_GH", json.dumps([sys.executable, str(HERE / "fake_gh.py"), str(tmp_path / "w")]))
    worlds = []

    def start(github=request.param, **settings):
        worlds.append(World(tmp_path / "w", template, github, **settings))
        return worlds[-1]

    yield start
    for w in worlds:
        w.end()


def solve(text):
    """Keep both sides of a conflict."""
    return re.sub(r"<{7}[^\n]*\n(.*?)={7}\n(.*?)>{7}[^\n]*\n", r"\2\1", text, flags=re.S)


both = pytest.mark.parametrize("make", [True, False], ids=["github", "local"], indirect=True)
opencode = pytest.param("opencode", marks=pytest.mark.skipif(not shutil.which("node"), reason="its stand-in needs Node"))
every_cli = pytest.mark.parametrize("cli", ["claude", "codex", "antigravity", opencode])


@every_cli
def test_from_join_to_merge(make, cli):
    w = make()
    a = w.agent(cli)
    assert a.code.startswith(cli)
    task = w.add("Make B two", a)
    text = a.take(["b.py"])
    assert str(a.copy.as_posix()) in text and "Make B two" in text
    a.put("b.py", "B = 2\n")
    assert w.state.locks["b.py"].agent == a.code
    a.finish("B is two now")
    t = w.ready(task)
    assert t.changed == ["b.py"] and t.result == "All tests passed." and t.url.endswith("/pull/1")
    body = json.loads((w.place / "gh.json").read_text())["prs"][0]["body"]
    assert "B is two now" in body and a.code in body and str(Path.home()) not in body
    w.merge(task)
    assert w.main("b.py") == "B = 2"
    until(lambda: "synapse/T1" not in git("branch", "--list", cwd=w.hub))


@every_cli
def test_the_gate(make, cli):
    w = make()
    a, other = w.agent(cli), w.agent("claude")
    with pytest.raises(Denied, match="no Synapse task"):
        a.write("a.py", "x")
    w.add("Change a.py", a)
    text = a.hear()
    with pytest.raises(Denied, match="Accept the task first"):
        a.write("a.py", "x")
    with pytest.raises(Denied, match="Accept the task first"):
        a.run(f'cd "{a.copy}" && python x.py')
    a.use("accept", code=re.search(r"with code (\w+)", text)[1], files=["a.py"], done_when="x")
    a.write("a.py", "A = 2\n")
    for path, why in ((w.root / "a.py", "not your copy"), (other.copy / "a.py", "not your copy"), (a.copy / ".synapse/goal.md", "remember"),
                      (a.copy / ".git", "belongs to Synapse"), (w.data / "address.json", "belongs to Synapse"), (Path.home() / "x.txt", "not in your copy")):  # fmt: skip
        with pytest.raises(Denied, match=why):
            a.write(str(path), "x")
    copy = a.copy.as_posix()
    for command, why in (("python x.py", "Start the command with"), (f'cd "{copy}" && git commit -am x', "git commit"), (f'cd "{copy}"; git push', "git push"),
                         (f'cd "{copy}" && gh pr merge 1', "gh pr"), (f'cd "{w.root.as_posix()}" && python x.py', "Start the command with"),
                         (f'cd "{copy}" && python "{w.root.as_posix()}/a.py"', "outside your copy"), (f'cd "{copy}" && type "{w.data}\\address.json"', "outside your copy")):  # fmt: skip
        with pytest.raises(Denied, match=why):
            a.run(command)
    a.run(f'cd "{copy}" && git status && git diff HEAD~1 -- a.py | cat')
    a.run(f'cd "{copy}"; python -m unittest')
    a.use("finish", summary="x")
    with pytest.raises(Denied, match="finished this task"):
        a.write("a.py", "A = 3\n")


@both
def test_1_main_conflicts(make):
    """You change the same line on main while an agent works."""
    w = make()
    a = w.agent()
    w.add("one", a)
    a.take()
    a.put("b.py", "B = 1\nAGENT = 1\n")
    w.push("b.py", "B = 1\nYOU = 1\n")
    a.finish()
    text = a.take()
    assert "CONFLICT in b.py" in text and "<<<<<<<" in a.read("b.py")
    assert "conflict marks in b.py" in a.use("finish", summary="x")
    a.put("b.py", solve)
    a.finish()
    w.ready("T1")
    w.merge("T1")
    assert "YOU" in w.main("b.py") and "AGENT" in w.main("b.py")


@both
def test_2_main_is_broken(make):
    """Nobody is blamed for it, and the task that repairs it can pass."""
    w = make()
    a, b = w.agent(), w.agent("codex")
    w.add("one", a)
    a.take()
    a.put("b.py", "B = 2\n")
    w.push("a.py", FILES["a.py"].replace("A = 1", "A = -1"))
    a.finish()
    t = w.wait("T1", "held")
    assert "already fails without T1" in t.message and t.rounds == 0
    w.add("repair a.py", b)
    b.take()
    b.put("a.py", lambda x: x.replace("A = -1", "A = 1"))
    b.finish()
    w.ready("T2")
    w.merge("T2")
    assert "tried again" in a.take()
    a.finish()
    w.ready("T1")
    w.merge("T1")
    assert w.main("b.py") == "B = 2"


@both
def test_3_the_work_below_is_sent_back(make):
    """T2 is built on T1 and changed b.py. T1 is sent back, and now needs b.py too."""
    w = make()
    a, b = w.agent(), w.agent("antigravity")
    w.add("one", a)
    a.take()
    a.put("a.py", lambda x: x.replace("A = 1", "A = 5"))
    a.finish()
    w.ready("T1")
    w.add("two", b)
    b.take()
    b.put("a.py", lambda x: x.replace("Z = 26", "Z = 27"))
    assert w.task("T2").stack == ["T1"] and "A = 5" in b.read("a.py")
    b.put("b.py", "B = 1\nTWO = 1\n")
    b.finish()
    w.wait("T2", "passed")
    w.call("retry", task="T1", text="Please change b.py too.")
    assert "Please change b.py too." in a.take()
    a.put("b.py", "B = 1\nONE = 1\n")
    assert w.task("T1").stack == [], "that would be a circle"
    a.finish()
    w.ready("T1")
    text = b.take()
    assert "CONFLICT in b.py" in text
    b.put("b.py", solve)
    b.finish()
    w.wait("T2", "passed")
    w.merge("T1")
    w.ready("T2")
    w.merge("T2")
    assert all(x in w.main("b.py") for x in ("ONE", "TWO")) and all(x in w.main("a.py") for x in ("Z = 27", "A = 5"))


def test_4_merged_while_it_is_changed_again(make):
    w = make()
    a = w.agent()
    w.add("one", a)
    a.take()
    a.put("b.py", "B = 2\n")
    a.finish()
    w.ready("T1")
    w.call("retry", task="T1", text="more")
    a.take()
    a.put("b.py", "B = 3\n")
    w.merge("T1")
    assert w.main("b.py") == "B = 2" and a.use("finish", summary="late") and a.failed
    number, asked = until(lambda: next(((n, x) for n, x in w.state.approvals.items() if x.kind == "recovered"), None))
    w.add("two", a)
    a.take()
    assert a.read("b.py") == "B = 2\n", "unfinished work reached the next task"
    a.put("a.py", lambda x: x + "NEW = 1\n")
    a.finish()
    assert w.ready("T2").changed == ["a.py"]
    w.call("approve", number=number)
    text = a.take()
    assert "continues T1" in text and a.read("b.py") == "B = 3\n"
    a.finish()
    assert w.ready("T3").changed == ["b.py"]
    w.merge("T3")
    assert w.main("b.py") == "B = 3"


@both
def test_5_rejected_while_others_build_on_it(make):
    w = make()
    a, b = w.agent(), w.agent("codex")
    w.add("one", a)
    a.take()
    a.put("a.py", lambda x: x.replace("A = 1", "A = 99"))
    a.finish()
    w.ready("T1")
    w.add("two", b)
    b.take()
    b.put("a.py", lambda x: x.replace("Z = 26", "Z = 27"))
    assert "A = 99" in b.read("a.py")
    w.close("T1")
    b.use("finish", summary="too late")
    assert b.failed
    assert "was dropped" in b.take()
    assert "A = 1\n" in b.read("a.py") and "Z = 27" in b.read("a.py")
    b.finish()
    w.ready("T2")
    w.merge("T2")
    assert "A = 1\n" in w.main("a.py") and "Z = 27" in w.main("a.py")


def test_6_a_secret_and_a_rejected_base(make):
    w = make()
    a, b = w.agent(), w.agent()
    w.add("one", a)
    a.take()
    a.put("a.py", lambda x: x.replace("A = 1", "A = 99"))
    a.put("only_t1.py", "X = 1\n")
    a.finish()
    w.ready("T1")
    w.add("two", b)
    b.take()
    b.put("a.py", lambda x: x.replace("Z = 26", f"Z = 27\nKEY = '{KEY}'"))
    b.finish()
    text = b.take()
    assert "an AWS key" in text and KEY not in text and KEY in b.read("a.py"), "the agent still has its own file"
    b.put("a.py", lambda x: x.replace(f"KEY = '{KEY}'\n", ""))
    b.finish()
    w.wait("T2", "passed")
    assert not any(x.kind == "secret" for x in w.state.approvals.values()), "the question is settled"
    for folder in (w.hub, w.root):
        assert KEY not in git("log", "-p", "--all", cwd=folder)
    assert KEY.encode() not in (w.data / "events.db").read_bytes()
    w.close("T1")
    w.ready("T2")
    w.merge("T2")
    assert "Z = 27" in w.main("a.py") and "A = 99" not in w.main("a.py")
    assert "only_t1.py" not in git("ls-tree", "--name-only", "main", cwd=w.hub)


@both
def test_7_a_squash_merge_keeps_a_later_change(make):
    """T2, built on T1, puts back a line that main had changed meanwhile. Then T1 is squash-merged."""
    w = make()
    a, b = w.agent(), w.agent("codex")
    w.add("one", a)
    a.take()
    a.put("a.py", lambda x: x.replace("A = 1", "A = 5"))
    a.finish()
    w.ready("T1")
    w.add("two", b)
    b.take()
    b.put("a.py", lambda x: x.replace("A = 5", "A = 6"))
    w.push("b.py", "B = 1000\n")
    b.finish()
    w.wait("T2", "passed")
    w.call("retry", task="T2", text="put B back")
    b.take()
    assert b.read("b.py") == "B = 1000\n", "it has the newest main"
    b.put("b.py", "B = 1\n")
    b.finish()
    w.wait("T2", "passed")
    w.merge("T1")
    w.ready("T2")
    w.merge("T2")
    assert w.main("b.py") == "B = 1" and "A = 6" in w.main("a.py")


def test_8_an_edit_after_finish(make):
    w = make()
    a = w.agent()
    w.add("one", a)
    a.take()
    a.put("b.py", "B = 2\n")
    a.use("finish", summary="x")
    with pytest.raises(Denied, match="finished"):
        a.write("b.py", "B = 3\n")
    a.end()
    w.ready("T1")
    (a.copy / "stray.txt").write_text("late")
    w.add("two", a)
    a.take()
    assert not (a.copy / "stray.txt").exists()
    a.put("a.py", lambda x: x + "N = 1\n")
    a.finish()
    assert w.ready("T2").changed == ["a.py"]


@both
def test_9_another_agent_continues(make):
    w = make()
    a, b = w.agent(), w.agent("antigravity")
    w.add("one", a)
    a.take()
    a.put("b.py", "B = 2\n")
    w.call("stop", agents=[a.code])
    with pytest.raises(Denied, match="You were stopped"):
        a.write("b.py", "B = 9\n")
    w.wait("T1", "held")
    w.call("assign", task="T1", agent=b.code)
    b.take()
    assert b.read("b.py") == "B = 2\n"
    b.put("b.py", "B = 2\nC = 3\n")
    b.finish()
    w.ready("T1")
    w.merge("T1")
    assert w.main("b.py") == "B = 2\nC = 3"
    a.use("lock", files=["b.py"])
    assert a.failed, "a late request from the old agent"
