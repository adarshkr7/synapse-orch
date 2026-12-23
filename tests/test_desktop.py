"""The desktop app: what its page may ask, what never reaches the page, and that it follows Synapse like the terminal does.

Everything runs without showing a window. One test runs the page itself in a hidden one."""

import http.client
import json
import os
import re
import subprocess
import sys
import threading
import time
from functools import partial
from pathlib import Path

import pytest

pytest.importorskip("webview", reason="the desktop app is optional: synapse-orch[desktop]")
from test_real import HERE, compiled, git  # noqa: E402, F401  (a fixture)
from test_service import kill, project, replay, until  # noqa: E402, F401  (a fixture)

import synapse.desktop  # noqa: E402
from synapse.desktop import app as app_module  # noqa: E402
from synapse.desktop.app import CALLS, App, Preferences  # noqa: E402
from synapse.desktop.picture import Picture, link  # noqa: E402
from synapse.desktop.server import Server  # noqa: E402
from synapse.desktop.window import COLOURS  # noqa: E402
from synapse.host import places, processes, wire  # noqa: E402

PAGE = Path(synapse.desktop.__file__).parent / "page"
JSON = {"Content-Type": "application/json"}
until = partial(until, limit=45)  # a first start runs git and several programs, perhaps while other tests keep the computer busy


class FakeShell:
    """A window that only remembers what it was asked."""

    def __init__(self):
        self.titles, self.themes, self.closed, self.folder = [], [], False, None

    def choose_folder(self):
        return self.folder

    def title(self, text):
        self.titles.append(text)

    def theme(self, name):
        self.themes.append(name)

    def close(self):
        self.closed = True


class Client:
    """The page without a browser: listens to the stream, and keeps everything that it was ever sent."""

    def __init__(self, app, shell):
        self.app, self.shell, self.server = app, shell, Server(app)
        self.raw, self.now, self.screens, self.troubles = b"", {}, [], []
        self.server.begin()

    def begin(self, root=None, demo=False):
        self.app.begin(root, demo)
        threading.Thread(target=self._listen, daemon=True).start()
        return self

    def ask(self, method, path, body=None, **headers):
        """One request, as the page sends it unless the test says otherwise. A header that is None is left out."""
        c = http.client.HTTPConnection(self.server.host, timeout=30)
        sent = {"Host": self.server.host, "Origin": f"http://{self.server.host}", "Sec-Fetch-Site": "same-origin", **{k.replace("_", "-"): v for k, v in headers.items()}}
        c.putrequest(method, path, skip_host=True)
        for name, value in {**({"Content-Length": str(len(body))} if body is not None else {}), **sent}.items():
            if value is not None:
                c.putheader(name, value)
        c.endheaders(body)
        reply = c.getresponse()
        found = reply.status, reply.read(), reply.headers
        c.close()
        return found

    def call(self, name, /, **args):
        status, body, _ = self.ask("POST", f"/{self.server.token}/call", json.dumps({"name": name, "args": args}).encode(), **JSON)
        self.raw += body
        if status != 200:
            return status
        answer = json.loads(body)
        return answer["value"] if "value" in answer else answer

    def run(self, line):
        """Type a line into the prompt, and read the answer as plain text."""
        reply = self.call("run", line=line)
        assert isinstance(reply, dict) and "refused" not in reply, reply
        return plain(reply.get("said", [])), reply

    def _listen(self):
        c = http.client.HTTPConnection(self.server.host)
        c.request("GET", f"/{self.server.token}/stream")
        for line in c.getresponse():
            self.raw += line
            if line.startswith(b"data: "):
                self._hear(json.loads(line[6:]))

    def _hear(self, message):
        """The same as hear() in main.js."""
        if screen := message.get("screen"):
            self.screens.append(screen)
        if whole := message.get("all"):
            self.now = whole
        change = dict(message.get("change", {}))
        if "trouble" in change:
            self.troubles.append(change["trouble"])
        for name in ("agents", "tasks", "asks", "approvals"):
            self.now[name] = {k: v for k, v in {**self.now.get(name, {}), **change.pop(name, {})}.items() if v is not None}
        self.now["lines"] = self.now.get("lines", []) + change.pop("lines", [])
        self.now |= change

    def seen(self):
        return plain(parts for _, parts, _ in self.now["lines"])

    def on(self, name, **more):
        """Wait for a screen."""
        return until(lambda: next((s for s in self.screens[-1:] if s["name"] == name and all(s.get(k) == v for k, v in more.items())), None))

    def end(self):
        self.server.shutdown()
        self.server.server_close()
        self.app.end()


def plain(lines):
    return "\n".join("".join(piece[0] for piece in parts) for parts in lines)


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    if not os.environ.get("SYNAPSE_HOME", "").startswith(str(tmp_path)):
        monkeypatch.setenv("SYNAPSE_HOME", str(tmp_path / "home"))
    shell = FakeShell()
    client = Client(App(shell), shell)
    yield client
    client.end()
    for data in (places.home() / "projects").glob("*"):  # closing the window does not stop Synapse
        if wire.alive(data):
            wire.call(data, "shut_down")
            wire.wait_for_end(data)


@pytest.fixture
def open_project(project, desktop):  # noqa: F811
    root, data = project
    desktop.begin(root, demo=True)
    until(lambda: desktop.now.get("project"))
    return desktop, root, data


@pytest.fixture
def slow_agents(project, monkeypatch):  # noqa: F811
    """The same, with agents that are still at work when the test gets to them."""
    root, data = project
    wire.call(data, "shut_down")
    until(lambda: not wire.alive(data))
    monkeypatch.setenv("SYNAPSE_DEMO_PACE", "20")
    wire.ensure_running(root, "--demo")
    return root, data


# ---- who may talk to it --------------------------------------------------------------------


def test_only_the_own_window_gets_in(desktop):
    desktop.app.begin(None, False)
    token, body = desktop.server.token, json.dumps({"name": "about", "args": {}}).encode()
    status, page, headers = desktop.ask("GET", f"/{token}/")
    assert status == 200 and b"<title>Synapse</title>" in page
    assert "default-src 'none'" in headers["Content-Security-Policy"] and "unsafe" not in headers["Content-Security-Policy"]
    assert "require-trusted-types-for 'script'" in headers["Content-Security-Policy"] and "Access-Control-Allow-Origin" not in headers
    assert headers["X-Content-Type-Options"] == "nosniff" and token not in str(headers)
    assert desktop.ask("POST", f"/{token}/call", body, **JSON)[0] == 200

    for path in ("/", "/index.html", "/wrong/", f"/{token}x/", f"/{token[:-1]}/", "/%C3%A9/"):
        assert desktop.ask("GET", path)[0] == 404, path
    for path in ("../app.py", "..%2fapp.py", "fonts/../../app.py", "C:/Windows/win.ini", "nothing.js", "fonts", "call"):
        assert desktop.ask("GET", f"/{token}/{path}")[0] == 404, path
    # A website that somehow learned the address, and a name that points at this computer.
    for wrong in ({"Origin": "https://example.com"}, {"Origin": "null"}, {"Host": "example.com"}, {"Host": f"localhost:{desktop.server.server_address[1]}"}, {"Sec_Fetch_Site": "cross-site"}, {"Sec_Fetch_Site": "same-site"}):
        assert desktop.ask("GET", f"/{token}/", **wrong)[0] == 404, wrong
        assert desktop.ask("GET", f"/{token}/stream", **wrong)[0] == 404, wrong
        assert desktop.ask("POST", f"/{token}/call", body, **JSON, **wrong)[0] == 403, wrong
    assert desktop.ask("POST", f"/{token}/call", body, **JSON, Origin=None)[0] == 403, "a form or a simple request has no such type"
    assert desktop.ask("POST", f"/{token}/call", body, Content_Type="text/plain")[0] == 403
    assert desktop.ask("POST", "/wrong/call", body, **JSON)[0] == 403
    assert desktop.ask("POST", f"/{token}/call", b"", **JSON, Content_Length="99999999")[0] == 413
    for method in ("PUT", "DELETE", "OPTIONS"):
        assert desktop.ask(method, f"/{token}/call", body, **JSON)[0] == 501, method
    for _ in range(50):  # the refusal arrives, although nobody wanted what was sent
        assert desktop.ask("POST", "/wrong/call", b"x" * 200_000, **JSON)[0] == 403


def test_only_listed_calls_with_the_right_arguments(desktop):
    desktop.begin()
    desktop.on("start")
    assert all(callable(getattr(App, name)) for name in CALLS)
    for name in ("_open", "begin", "end", "submit", "listen", "call", "__init__", "loop", "shell", "", "nothing"):
        assert desktop.call(name) == 400, name
    assert desktop.call("theme") == 400 and desktop.call("theme", name=1) == 400 and desktop.call("theme", name="dark", more=1) == 400
    assert desktop.call("history", what="", before="1") == 400 and desktop.call("history", what="", before=True) == 400, "true is no number"
    assert desktop.call("confirm", number=1, yes=1) == 400
    for body in (b"", b"x", b"[]", b"{}", b'{"name":"about"}', b'{"name":["about"],"args":{}}', b'{"name":"about","args":[]}', b"\xff"):
        assert desktop.ask("POST", f"/{desktop.server.token}/call", body, **JSON)[0] == 400, body
    assert "refused" in desktop.call("run", line="hello"), "no project is open"
    assert desktop.call("theme", name="dark") is None and Preferences().theme == "dark" and desktop.shell.themes == ["dark"]
    desktop.call("theme", name="purple")
    assert Preferences().theme == "dark"
    assert Preferences().surface == "glass" and b'data-surface="glass"' in desktop.ask("GET", f"/{desktop.server.token}/")[1]
    desktop.call("surface", name="solid"), desktop.call("surface", name="wood")
    desktop.call("tone", name="petrol"), desktop.call("tone", name="purple")
    assert Preferences().tone == "petrol" and b'data-tone="petrol"' in desktop.ask("GET", f"/{desktop.server.token}/")[1]
    style = (PAGE / "app.css").read_text(encoding="utf-8")
    assert all(f"--ground: {ground};" in style and f"--ink: {ink};" in style for tone in COLOURS.values() for ground, ink in tone.values()), "the title bar has the page's colours"
    desktop.call("layout", name="compact"), desktop.call("layout", name="tiny")
    assert Preferences().layout == "compact" and b'data-layout="compact"' in desktop.ask("GET", f"/{desktop.server.token}/")[1]
    assert Preferences().surface == "solid" and Preferences().theme == "dark" and b'data-surface="solid"' in desktop.ask("GET", f"/{desktop.server.token}/")[1]
    assert b"dark" in desktop.ask("GET", f"/{desktop.server.token}/")[1] and b"{theme}" not in desktop.ask("GET", f"/{desktop.server.token}/")[1]


def test_the_page_never_makes_html_out_of_text():
    html = (PAGE / "index.html").read_text(encoding="utf-8")
    assert not re.search(r"\son\w+\s*=|\sstyle\s*=|<style|javascript:|https?:", html), "no inline code, and nothing from elsewhere"
    assert all(not inside.strip() for inside in re.findall(r"<script[^>]*>(.*?)</script>", html, re.S))
    for f in PAGE.glob("*.js"):
        code = f.read_text(encoding="utf-8")
        found = re.findall(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|DOMParser|createContextualFragment|srcdoc|\beval\(|new Function|setTimeout\(\"|localStorage|window\.open", code)
        assert not found, (f.name, found)
        assert set(re.findall(r"https?://[^\s\"'`]+", code)) <= {"http://www.w3.org/2000/svg"}, f.name
    assert not re.search(r"https?:|@import|url\((?!\"fonts/)", (PAGE / "app.css").read_text(encoding="utf-8"))
    assert (PAGE / "fonts" / "OFL.txt").read_text(encoding="utf-8").count("SIL OPEN FONT LICENSE")


BAD_LINKS = ("http://github.com/o/r/pull/1", "javascript:alert(1)", "file:///C:/Windows", "https://", "https://a b/", "https://x/\n", 'https://x/"', "https://a@b/", "ms-settings:", "\\\\server\\share")


def test_only_https_links_open_and_only_from_the_state(open_project, monkeypatch):
    client, _, _ = open_project
    opened = []
    monkeypatch.setattr(app_module.webbrowser, "open", opened.append)
    client.run("Fix src/a.py")
    until(lambda: "T1" in client.now["tasks"])
    t = client.app.session.state.tasks["T1"]
    for t.url in ("", *BAD_LINKS):
        assert client.call("open_pull_request", task="T1") is False and not link(t), t.url
    assert client.call("open_pull_request", task="https://example.com") is False, "the page names a task, never an address"
    assert not opened
    t.url = "https://github.com/o/r/pull/1"
    assert client.call("open_pull_request", task="T1") is True and opened == [t.url]


# ---- working in a project ----------------------------------------------------------------------


def test_using_it_like_the_terminal(open_project):
    client, root, data = open_project
    client.run("/goal Ship it")
    client.call("open_agents", cli="claude", model="opus", count=2, role="tests")
    until(lambda: len(client.now["agents"]) == 2 and client.now["facts"]["goal"] == "Ship it")
    code, other = client.now["order"]
    a = client.now["agents"][code]
    assert a["cli"] == "claude" and a["simulated"] and a["role"] == "tests" and a["digits"] == code[-4:]
    assert [f"/stop {code} "] in [x[:1] for x in client.call("suggest", line=f"/stop {code[-4:]}")]

    client.run("Fix src/auth.py")
    until(lambda: "T1 is done" in client.seen())
    assert client.now["tasks"]["T1"]["over"] and "Fix src/auth.py" in plain(client.call("look", kind="task", of="T1"))
    assert "T1" in plain(client.call("look", kind="report", of="")) and code in plain(client.call("look", kind="agent", of=code))
    assert client.run("/tasks T1")[1]["view"] == {"name": "task", "of": "T1"} and client.run("/tasks")[1]["view"] == {"name": "tasks"}
    past = client.call("history", what="T1", before=0)
    assert past["more"] == 0 and "Fix src/auth.py" in plain(row[2] for row in past["rows"])

    client.run(f"/stop {code}")
    until(lambda: client.now["agents"][code]["mood"] == "stopped")
    client.run("/resume all")
    until(lambda: client.now["agents"][code]["mood"] != "stopped")
    client.call("configure", name="test", value="pytest -q")
    until(lambda: any(s["name"] == "test" and s["value"] == "pytest -q" for s in client.now["settings"]))
    client.call("configure", name="test", value="")
    until(lambda: any(s["name"] == "test" and not s["value"] for s in client.now["settings"]))
    assert "no agent" in client.run("@9999 hi")[0] and "Did you mean /brief" in client.run("/brif")[0]

    said, reply = client.run("/shutdown")
    assert "shut down?" in said and "(y/n)" not in said
    assert "Nothing was changed" in plain(client.call("confirm", number=reply["confirm"], yes=False)["said"])
    assert "Nothing was changed" in plain(client.call("confirm", number=reply["confirm"], yes=True)["said"]), "an old question cannot be answered any more"
    assert wire.alive(data)

    # Whatever was sent piece by piece is the same as everything at once, and the same as in the terminal.
    state = replay(data)
    whole = json.loads(json.dumps(Picture().whole(state, time.time())))
    until(lambda: client.app.session.state.seq == state.seq)
    time.sleep(0.2)
    assert set(client.now["agents"]) == set(whole["agents"]) and client.now["order"] == whole["order"]
    assert client.now["asks"] == whole.get("asks", {}) and client.now["tasks"] == whole["tasks"] and client.now["facts"] == whole["facts"] and client.now["files"] == whole["files"]

    client.call("confirm", number=client.run("/shutdown")[1]["confirm"], yes=True)
    client.on("ended")
    until(lambda: not (data / "address.json").exists())


def test_the_steps_of_a_prompt_and_replies(open_project):
    client, _, data = open_project
    wire.call(data, "config", name="workflow", value="ask")
    client.call("open_agents", cli="claude", model="opus", count=3, role="")
    until(lambda: len(client.now["agents"]) == 3)
    code = client.now["order"][0]
    client.run(f"@{code} which model are you using")
    r = until(lambda: next(iter(client.now["replies"]), None))
    assert r["agent"] == code and r["question"] == "which model are you using" and "no model behind me" in r["text"] and r["to"] == "T1"
    assert "Reply from " in client.seen() and "no model behind me" in client.now["tasks"]["T1"]["note"] and not client.now["tasks"]["T1"]["verified"]
    until(lambda: "no model behind me" in client.now["agents"][code]["last"]["reply"])
    assert "no model behind me" in plain(client.call("look", kind="agent", of=code)) and not client.now["asks"], "a question has no steps"

    client.run("Fix src/auth.py and improve src/api.py")
    number, x = until(lambda: next(((n, x) for n, x in client.now["approvals"].items() if x["kind"] == "plan"), None))
    assert x["ask"] == "A1" and "improve src/api.py" in x["text"]
    a = client.now["asks"]["A1"]
    assert [step[0] for step in a["steps"]] == ["plan", "work", "verify", "judge", "you", "lessons"] and a["steps"][0][2] == "yours" and a["yours"] and a["at"] == "Plan"
    client.run(f"/approve {number}")
    seen = until(lambda: next((t for t in client.now["tasks"].values() if t["status"] == "in review" and t["ask"] == "A1"), None))
    assert seen["sure"] and seen["verified"].startswith("verified by claude-opus-") and "of 10 by claude-opus-" in seen["whole"]
    assert any(t["job"] for t in client.now["tasks"].values()) and client.now["facts"]["done"] <= 3, "jobs are not counted as tasks"
    assert client.run("/tasks A1")[1]["view"] == {"name": "ask", "of": "A1"} and client.run("/history a1")[1]["view"] == {"name": "history", "of": "A1"}
    assert "verified by" in plain(client.call("look", kind="ask", of="A1")) and "Fix src/auth.py" in plain(row[2] for row in client.call("history", what="A1", before=0)["rows"])
    until(lambda: not client.now["asks"])

    client.call("configure", name="skip", value="verify, judge")
    until(lambda: next(s for s in client.now["settings"] if s["name"] == "skip")["several"] == [["plan", False], ["verify", True], ["judge", True], ["lessons", False]])
    old = set(client.now["tasks"])
    client.run("Fix src/auth.py")
    number = until(lambda: next((n for n, x in client.now["approvals"].items() if x["kind"] == "plan"), None)) if client.now["approvals"] else 0
    assert not number, "one task is not worth a question"
    t = until(lambda: next((t for t in client.now["tasks"].values() if t["status"] == "in review" and t["id"] not in old and t["text"] == "Fix src/auth.py"), None))
    assert not t["sure"] and t["verified"] == "not verified: this step is switched off"


def test_questions_and_decisions(slow_agents, open_project):
    client, _, data = open_project
    client.run("/add codex")
    client.run("Improve src/a.py, src/b.py, src/c.py, src/d.py and src/e.py")
    t = until(lambda: next((t for t in replay(data).tasks.values() if t.status == "active"), None))
    wire.call(data, "ask", agent=t.agent, attempt=t.attempt, text="Which one first?")
    number, question = until(lambda: next(iter(client.now["approvals"].items()), None))
    assert question["kind"] == "question" and question["text"] == "Which one first?" and question["agent"] == t.agent
    assert client.now["agents"][t.agent]["mood"] == "needs" and until(lambda: client.shell.titles[-1].startswith("(1) "))
    client.run(f"/answer {number} The smallest")
    until(lambda: not client.now["approvals"])
    assert "The smallest" in client.seen()

    for n, answer in ((1, "/approve"), (2, "/deny")):
        wire.call(data, "saved", agent=t.agent, task=t.id, found=[{"path": "a.py", "line": n, "what": "a key", "print": f"p{n}"}])
        number, x = until(lambda: next(iter(client.now["approvals"].items()), None))
        assert x["kind"] == "secret" and "a.py" in x["text"] and x["yes"] and x["no"]
        client.run(f"{answer} {number}")
        until(lambda: not client.now["approvals"])


def test_an_agent_whose_window_was_closed(open_project):
    client, _, data = open_project
    client.call("open_agents", cli="claude", model="opus", count=3, role="")
    one, two, three = until(lambda: (a := replay(data).agents) and len(a) == 3 and all(x.pid and x.session for x in a.values()) and list(a.values()))
    assert "simulated" in plain(client.run(f"/show {one.code}")[1]["said"])
    client.run(f"/stop {three.code}")
    until(lambda: client.now["agents"][three.code]["status"] == "stopped")
    for a in (one, two, three):
        processes.end(a.pid)
    until(lambda: client.now["agents"][one.code]["lost"] and client.now["agents"][two.code]["lost"])
    assert "because its window was closed" in client.seen() and not client.now["agents"][three.code]["lost"], "you had stopped that one"
    client.call("leave_closed", agents=two.code)
    until(lambda: not client.now["agents"][two.code]["lost"])
    assert client.now["agents"][two.code]["status"] == "closed" and client.now["agents"][one.code]["lost"]
    client.run(f"/resume {one.code}")
    until(lambda: not client.now["agents"][one.code]["lost"] and client.now["agents"][one.code]["status"] == "idle")


def test_a_request_for_a_variable(slow_agents, open_project):
    client, root, data = open_project
    (root / ".env").write_text("DATABASE_URL=postgres://me:hunter2@db/shop\n", encoding="utf-8")
    client.run("/add codex")
    client.run("Improve src/a.py, src/b.py, src/c.py, src/d.py and src/e.py")
    t = until(lambda: next((t for t in replay(data).tasks.values() if t.status == "active"), None))
    wire.call(data, "variable", agent=t.agent, attempt=t.attempt, name="DATABASE_URL", why="The tests need a database.")
    number, x = until(lambda: next(iter(client.now["approvals"].items()), None))
    assert x["variable"] == "DATABASE_URL" and "The tests need a database." in x["text"]
    assert "the real value" in client.run("/env DATABASE_URL real")[0]
    assert client.run("/env")[1]["view"] == {"name": "environment"}
    assert client.call("env")[0]["variables"][0] | {"give": "real"} == client.call("env")[0]["variables"][0]
    client.run(f"/deny {number}")
    until(lambda: not client.now["approvals"])
    assert b"hunter2" not in client.raw


def test_a_value_is_only_ever_the_answer_to_a_click_on_it(open_project):
    client, root, data = open_project
    real, test, new = "postgres://me:made-up-real@db/shop", "made-up-test\nwith two lines", "made-up-new"
    (root / ".env").write_text(f"# mine\nDATABASE_URL={real}\n", encoding="utf-8")
    at = {"file": ".env", "name": "DATABASE_URL"}
    assert [(v["name"], v["give"], v["set"], v["test"]) for v in client.call("env")[0]["variables"]] == [("DATABASE_URL", "nothing", True, False)]
    for name, args in (("env_give", {"how": "real"}), ("env_test", {"value": test}), ("env_give", {"how": "nothing"})):
        assert "DATABASE_URL" in client.call(name, **at, **args)
    assert "OTHER" in client.call("env_set", file=".env", name="OTHER", value=new)
    # What is refused does not repeat the value either.
    for args in ({"file": ".env", "name": "1 bad"}, {"file": "../other/.env", "name": "X"}, {"file": "", "name": "DATABASE_URL"}, {"file": ".env", "name": "X\n"}):
        for name in ("env_set", "env_test"):
            assert set(client.call(name, **args, value=new)) == {"refused"}, args
    assert client.call("env_set", **at, value=1) == 400 and client.call("env_value", **at, which="both") == 400 and client.call("env_set", value=new) == 400
    for line in ("/env", "/env DATABASE_URL", "/history", "/report", "/brief", "/env OTHER real"):
        client.run(line)
    until(lambda: "Agents now get the real value for OTHER" in client.seen())
    desktop = client.app.session
    parts = [x.encode() for x in (real, "made-up")]
    assert not any(x in client.raw for x in parts) and "made-up" not in str(vars(desktop)) + str(client.shell.titles) + repr(desktop.state)

    assert client.call("env_value", **at, which="real") == real and client.call("env_value", **at, which="test") == test
    assert client.raw.count(b"made-up") == 2, "once for each answer, and nowhere else"
    assert (root / ".env").read_text(encoding="utf-8") == f"# mine\nDATABASE_URL={real}\nOTHER={new}\n"
    client.call("env_remove", file=".env", name="OTHER")
    assert (root / ".env").read_text(encoding="utf-8") == f"# mine\nDATABASE_URL={real}\n"
    kept = {f.name for f in places.home().rglob("*") if f.is_file() and f.suffix != ".lock" and b"made-up" in f.read_bytes()}
    assert kept <= {"env.json"}, "only the test values, in the one file for them"


def test_the_secret_stays_out_of_the_page(open_project):
    client, _, data = open_project
    client.run("/add claude")
    client.run("Fix src/a.py")
    until(lambda: "T1 is done" in client.seen())
    for line in ("/brief", "/tasks", "/files", "/report", "/history", "/config", "/help", "/deps", "/approvals"):
        client.run(line)
    client.call("about")
    session = replay(data).agents[client.now["order"][0]].session
    for secret in (wire.address(data)["secret"], session):
        assert secret and secret.encode() not in client.raw


def test_it_survives_a_crash_of_synapse(open_project):
    client, _, data = open_project
    client.run("/goal Survive")
    client.run("/add claude")
    until(lambda: client.now["agents"])
    kill(data)
    until(lambda: any("Starting it again" in x for x in client.troubles))
    until(lambda: client.troubles[-1] == "" and wire.alive(data))
    client.run("Fix src/a.py")
    until(lambda: "T1 is done" in client.seen())
    assert client.now["facts"]["goal"] == "Survive" and client.seen().count("Fix src/a.py") >= 1

    again = Client(client.app, client.shell)  # the page was loaded again: it gets everything at once
    again.server.shutdown()
    again.server = client.server
    threading.Thread(target=again._listen, daemon=True).start()
    until(lambda: again.now.get("project"))
    assert again.now["tasks"] == client.now["tasks"]


# ---- choosing a project, and a first start ------------------------------------------------------------


@pytest.fixture
def folder(tmp_path, monkeypatch, compiled):  # noqa: F811
    """A folder without a repository, a home folder of its own, and stand-ins for the three CLIs."""
    home, root = tmp_path / "my home", tmp_path / "my shop"
    (home / ".claude").mkdir(parents=True)
    (root / "src").mkdir(parents=True)
    (root / "src/app.py").write_text("print('hello')\n")
    for name in ("USERPROFILE", "HOME"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.setenv("SYNAPSE_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("SYNAPSE_QUIET", "1")
    for cli in ("CLAUDE", "CODEX", "ANTIGRAVITY", "OPENCODE"):
        monkeypatch.setenv(f"SYNAPSE_PROGRAM_{cli}", json.dumps([sys.executable, str(HERE / "puppet.py")]))
    for name in ("GIT_AUTHOR", "GIT_COMMITTER"):
        monkeypatch.setenv(f"{name}_NAME", "t")
        monkeypatch.setenv(f"{name}_EMAIL", "t@example.invalid")
    return root


NO = {"yes": False, "leave_out_large": False, "with_secrets": False}
YES = {"yes": True, "leave_out_large": True, "with_secrets": False}


def test_a_first_start(desktop, folder):
    big = folder / "video.mp4"
    with big.open("wb") as f:
        f.truncate(60_000_000)
    (folder / "deploy.pem").write_text("-----BEGIN RSA PRIVATE KEY-----\nMIIEpAIBAAKCAQEA7\n")
    desktop.begin()
    assert desktop.on("start")["recent"] == []
    desktop.call("choose_folder")  # cancelled
    assert desktop.screens[-1]["name"] == "start"

    desktop.shell.folder = str(folder)
    desktop.call("choose_folder")
    assert desktop.on("setup", step="repository")["root"] == str(folder)
    desktop.call("setup", step="commit", **YES)  # not what the screen asks
    desktop.call("setup", step="repository", **NO)
    desktop.on("start", said="Nothing was changed.")
    assert not (folder / ".git").exists()

    desktop.call("choose_folder")
    desktop.on("setup", step="repository")
    desktop.call("setup", step="repository", **YES)
    step = desktop.on("setup", step="commit")
    assert step["large"] == ["video.mp4"] and step["secrets"] == ["deploy.pem"] and step["files"] == 3
    desktop.call("setup", step="commit", **YES)  # the page does not offer this; the app refuses it anyway
    until(lambda: "Nothing was committed" in desktop.on("setup", step="commit").get("said", ""))
    assert subprocess.run(["git", "rev-parse", "HEAD"], cwd=folder, capture_output=True).returncode, "nothing was committed"

    (folder / "deploy.pem").unlink()
    desktop.call("again")
    desktop.on("setup", step="commit", secrets=[])
    desktop.call("setup", step="commit", **YES)
    assert len(desktop.on("setup", step="connect")["found"]) == 4
    assert git("ls-files", cwd=folder).split() == [".gitignore", "src/app.py"] and "/video.mp4" in (folder / ".gitignore").read_text()
    desktop.call("setup", step="connect", **YES)
    assert sum("is connected" in x for x in desktop.on("setup", step="connected")["told"]) == 4
    assert (folder / ".claude/settings.local.json").exists() and git("status", "--porcelain", cwd=folder) == ""

    desktop.call("again")
    until(lambda: desktop.now.get("project") == "my shop")
    assert desktop.now["root"] == str(folder) and not desktop.now["demo"]
    data = desktop.app.session.data
    desktop.call("leave_project")
    recent = desktop.on("start")["recent"]
    assert [p["name"] for p in recent] == ["my shop"] and recent[0]["running"] and wire.alive(data), "it goes on without the window"
    desktop.call("open_project", id="../elsewhere")
    desktop.on("start", said="That project is not there any more.")
    desktop.now = {}
    desktop.call("open_project", id=recent[0]["id"])
    until(lambda: desktop.now.get("project") == "my shop")
    wire.call(data, "shut_down")
    desktop.on("ended")
    until(lambda: not (data / "address.json").exists())


def test_what_goes_wrong_is_said(desktop, tmp_path, monkeypatch):
    def broken(*_):
        raise wire.NotRunning("Synapse did not start. See service.log.")

    monkeypatch.setattr(wire, "ensure_running", broken)
    desktop.begin(tmp_path, demo=True)
    assert "service.log" in desktop.on("problem")["text"]
    desktop.call("close")
    assert desktop.shell.closed


def test_without_the_optional_part(monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "webview", None)
    monkeypatch.delitem(sys.modules, "synapse.desktop.window", raising=False)
    assert synapse.desktop.main(None) == 1
    out = capsys.readouterr()
    assert "synapse-orch[desktop]" in out.out + out.err


# ---- the page itself, in a hidden window ------------------------------------------------------------------

NASTY = [
    "<img src=x onerror='window.hacked=1'><script>window.hacked=2</script>",
    "</textarea></title><svg onload=window.hacked=3>",
    "\"><iframe srcdoc=\"<script>parent.hacked=4</script>\"></iframe>",
    "javascript:window.hacked=5 {{7*7}} ${window.hacked=6} \u202eabc\x1b[31m",
]

HIDDEN = """
import faulthandler, functools, json, sys, threading, time, webview
faulthandler.dump_traceback_later(100, exit=True)  # says where it hangs
from pathlib import Path
from synapse.desktop import window
webview.create_window = functools.partial(webview.create_window, hidden=True)
kept = []
begin = window.Window.open
def opened(self, home):
    begin(self, home)
    kept.append(self)
    threading.Thread(target=look, daemon=True).start()
window.Window.open = opened

def look():
    self = kept[0]
    try:
        assert self.view.events.loaded.wait(20), "the page did not load"
        def plain(found):  # a Mac hands over its own kinds of numbers and lists
            if found is None or isinstance(found, (bool, str)):
                return found
            if isinstance(found, (int, float)):
                return int(found) if found == int(found) else float(found)
            return [plain(x) for x in found]
        def js(code):
            return plain(self.view.run_js(code))
        def wait(code, limit=20):
            end = time.monotonic() + limit
            while not js(code):
                assert time.monotonic() < end, "waited in vain for " + code + " in " + js("document.body.innerText")[-1500:]
                time.sleep(.1)
        js("window.blocked=[];addEventListener('securitypolicyviolation',e=>blocked.push(e.violatedDirective+' '+e.blockedURI));addEventListener('error',e=>blocked.push(String(e.message)));1")
        wait("!document.querySelector('#project').hidden && document.querySelectorAll('.agent').length>0")
        time.sleep(.5)
STEPS
        print("RESULT " + json.dumps(out), flush=True)
    except BaseException as problem:
        print("PROBLEM " + repr(problem), flush=True)
    finally:
        self.view.destroy()

from synapse.desktop import main
sys.exit(main(Path(sys.argv[1]), demo=True))
"""

HOSTILE = """
        seen = []
        wait("!!document.querySelector('#replies .said') && !!document.querySelector('.ask')")
        seen.append(js("document.querySelector('#replies').innerText + document.querySelector('#asks').innerText"))
        js("document.querySelector('.ask').click();1"); time.sleep(.6)
        seen.append(js("document.querySelector('#detail').innerText"))
        for i in range(js("document.querySelectorAll('.tab').length")):
            js(f"document.querySelectorAll('.tab')[{i}].click();1")
            time.sleep(.5)
            seen.append(js("document.body.innerText"))
        js("document.querySelectorAll('.tab')[1].click();1"); time.sleep(.3)
        js("document.querySelector('.task-row .title').click();1"); time.sleep(.6)
        seen.append(js("document.querySelector('#detail').innerText"))
        js("location.href='https://example.com/';1"); time.sleep(.7)
        out = {
            "text": seen, "hacked": js("String(window.hacked)"), "blocked": js("window.blocked"), "at": js("location.host"), "home": self.home.split("/")[2],
            "strange": js("[...document.querySelectorAll('iframe,object,embed,script:not([src]),img:not([src$=\\"logo.png\\"]),a[href],[onerror],[onload]')].map(x=>x.outerHTML.slice(0,99))"),
        }
"""

# The clock of the page is moved, so that nobody has to wait for a minute.
VALUES = """
        js("window.ahead=0;window.away=false;const real=Date.now.bind(Date);Date.now=()=>real()+ahead;Object.defineProperty(document,'hidden',{get:()=>away});document.dispatchEvent(new Event('visibilitychange'));1")
        FOUND = "([...document.querySelectorAll('input,textarea')].map(x=>x.value).join(' ')+document.documentElement.outerHTML+document.title+location.href+JSON.stringify(history.state)).includes('made-up')"
        press = lambda what: js(f"document.querySelector({json.dumps(what)}).click();1")
        eye, pen, page = "[data-at='.env DATABASE_URL show real']", "[data-at='.env DATABASE_URL edit real']", "document.querySelectorAll('.tab')[3].click();1"
        def show():
            wait(f"!!document.querySelector({json.dumps(eye)})")
            press(eye)
            wait("!!document.querySelector('.value.open')")
        out = {"fields": js("document.querySelectorAll('#needs textarea, #needs input').length"), "asks": js("document.querySelector('#needs').innerText")}
        press("#needs .strong")
        wait("!!document.querySelector('dialog')")
        out["add"] = js("document.querySelector('dialog').innerText")
        out["safe"] = js("[...document.querySelectorAll('dialog textarea, dialog input')].every(x=>x.autocomplete==='off'&&x.spellcheck===false)")
        press("dialog .quiet")
        wait("!document.querySelector('dialog')")
        out["rows"], out["before"] = js("document.querySelector('.env-files').innerText"), js(FOUND)
        show()
        out["shown"], out["elements"] = js("document.querySelector('.value.open code').textContent"), js("document.querySelector('.value.open code').children.length")
        press(eye)
        out["hidden again"] = js(FOUND)
        show()
        js("document.querySelectorAll('.tab')[1].click();1")
        out["page left"] = js(FOUND)
        js(page)
        show()
        js("ahead+=55000;1"); time.sleep(1.6)
        out["after 57 seconds"] = js(FOUND)
        js("ahead+=5000;1")
        wait("!" + FOUND)
        press(pen)
        wait("document.querySelector('dialog textarea')?.value.includes('made-up')")
        out["covered"] = js("getComputedStyle(document.querySelector('dialog textarea')).webkitTextSecurity")
        js("away=true;document.dispatchEvent(new Event('visibilitychange'));ahead+=40000;document.querySelector('dialog textarea').dispatchEvent(new Event('input'));1"); time.sleep(1.6)
        out["window hidden for 40 seconds"] = js(FOUND)
        js("ahead+=25000;1")
        wait("!document.querySelector('dialog') && !" + FOUND)
        js("away=false;document.dispatchEvent(new Event('visibilitychange'));1")
        show()
        press(pen)
        wait("document.querySelector('dialog textarea')?.value.includes('made-up')")
        js("fetch('call',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({name:'leave_project',args:{}})});1")
        wait("document.querySelector('#project').hidden")
        out["project left"], out["names left"] = js(FOUND), js("document.querySelector('#environment').textContent")
        out |= {"hacked": js("String(window.hacked)"), "blocked": js("window.blocked"), "stored": js("localStorage.length + sessionStorage.length")}
"""


def in_the_real_page(root, steps):
    """Runs the app with a window that is never shown, and returns what the steps found there."""
    done = subprocess.run([sys.executable, "-c", HIDDEN.replace("STEPS", steps.strip("\n")), str(root)], capture_output=True, text=True, encoding="utf-8", timeout=120)
    found = re.search(r"^RESULT (.*)$", done.stdout, re.M)
    if not found and ("could not be opened" in done.stderr or sys.platform.startswith("linux")):
        pytest.skip("no window can be opened here")
    assert found, done.stdout + done.stderr
    return json.loads(found[1]), done


def test_hostile_text_stays_text_in_the_real_page(slow_agents):
    root, data = slow_agents
    wire.call(data, "open", cli="claude")
    until(lambda: any(a.session for a in replay(data).agents.values()))
    wire.call(data, "goal", text=NASTY[0])
    for text in NASTY:
        wire.call(data, "note", kind="note", text=text)
    question = wire.call(data, "add", text=f"{NASTY[0]} why?")["task"]
    q = until(lambda: (t := replay(data).tasks[question]).status == "active" and t, limit=120)
    wire.call(data, "finish", agent=q.agent, attempt=q.attempt, summary="\n".join(NASTY))
    wire.call(data, "config", name="workflow", value="full")
    wire.call(data, "add", text=f"{NASTY[0]} in src/<b>x</b>.py", agent=q.agent)
    t = until(lambda: next((t for t in replay(data).tasks.values() if t.status == "active"), None), limit=120)  # at this pace one step takes up to a minute
    wire.call(data, "report", agent=t.agent, attempt=t.attempt, text=NASTY[1])
    wire.call(data, "ask", agent=t.agent, attempt=t.attempt, text=NASTY[2])
    plan = wire.call(data, "add", text=f"{NASTY[1]} plan this")["job"]  # it waits, because the only agent is at work
    assert replay(data).tasks[plan].about == "A2"
    result, _ = in_the_real_page(root, HOSTILE)
    assert result["hacked"] == "undefined" and result["strange"] == [] and result["blocked"] == [], result
    assert result["at"] == result["home"], "nothing may lead away from the page"
    text = "\n".join(result["text"])
    assert "<img src=x onerror=" in text and "<iframe srcdoc=" in text and "{{7*7}}" in text and "\x1b" not in text and "\u202e" not in text


def test_a_value_does_not_stay_in_the_real_page(slow_agents):
    root, data = slow_agents
    value = '<img src=x onerror="window.hacked=1">made-up'
    (root / ".env").write_text(f"DATABASE_URL='{value}'\n", encoding="utf-8")
    wire.call(data, "open", cli="claude")
    until(lambda: any(a.session for a in replay(data).agents.values()))
    wire.call(data, "add", text="Improve src/a.py, src/b.py, src/c.py, src/d.py, src/e.py and src/f.py")
    t = until(lambda: next((t for t in replay(data).tasks.values() if t.status == "active"), None))
    wire.call(data, "variable", agent=t.agent, attempt=t.attempt, name="REDIS_URL", why="The tests need it.")
    result, done = in_the_real_page(root, VALUES)
    assert result["fields"] == 0 and "asks for a variable" in result["asks"] and "Choose a value" in result["asks"], "a value must not be typed as an answer"
    assert "Add REDIS_URL" in result["add"] and f"{t.agent} waits for it" in result["add"] and result["safe"]
    assert "DATABASE_URL" in result["rows"] and result["before"] is False
    assert result["shown"] == value and result["elements"] == 0 and result["covered"] == "disc"
    assert result["after 57 seconds"] and result["window hidden for 40 seconds"], "not too early either"
    assert not (result["hidden again"] or result["page left"] or result["project left"] or result["names left"])
    assert result["hacked"] == "undefined" and result["blocked"] == [] and result["stored"] == 0
    assert "made-up" not in done.stderr + str([x for k, x in result.items() if k != "shown"])
    assert (root / ".env").read_text(encoding="utf-8") == f"DATABASE_URL='{value}'\n", "looking changes nothing"
