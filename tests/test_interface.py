"""The commands and the screen, against the real background process with simulated agents."""

import re
import time
from pathlib import Path

import pytest
from rich.text import Text
from test_service import project, until  # noqa: F401  (a fixture)

from synapse.core.kernel import Refused
from synapse.core.settings import SETTINGS
from synapse.core.state import State
from synapse.host import wire
from synapse.tui import views
from synapse.tui.app import Card, Prompt, SynapseApp
from synapse.tui.commands import COMMANDS, Console

DOCS = (Path(__file__).parent.parent / "commands.md").read_text(encoding="utf-8")


def test_the_documents_and_the_program_agree():
    written = set(re.findall(r"^\| `/([a-z]+)", DOCS, re.M))
    assert written == set(COMMANDS), written ^ set(COMMANDS)
    settings = re.findall(r"^\| `([a-z-]+)` \| (?:none|`(\w+)`) \|", DOCS, re.M)
    assert dict(settings) == {name: default for name, (default, _) in SETTINGS.items()}


@pytest.mark.parametrize("nasty", ["\x1b[2J\x1b[31mred", "\x1b]0;title\x07x", "a\rb", "\u202eabc", "\x9b31mx"])
def test_agents_cannot_control_the_terminal(nasty):
    assert not re.search(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202e]", views.clean(nasty)) and "[31m" not in views.clean("\x1b[31mred")


async def test_wrong_input_never_crashes():
    async def send(op, **args):
        raise Refused(f"the kernel refused {op}")

    c = Console(State(), [], send)
    for name in COMMANDS:
        for rest in ("", " ", " nonsense", " 12345 x y z", " T1 T2 T3", " \u202e\x1b[2J"):
            reply = await c.run(f"/{name}{rest}")
            assert reply.text or reply.action, f"/{name}{rest}"
    assert "Did you mean /brief" in str((await c.run("/brif")).text)
    assert "no agent" in str((await c.run("@9999 hi")).text)
    for line in ("", "/", "/s", "@", "/stop ", "/priority T1 ", "/config ", "/nonsense x"):
        c.suggestions(line)


async def wait(p, condition):
    end = time.monotonic() + 40
    while not condition():
        assert time.monotonic() < end, "it took too long"
        await p.pause(0.05)


async def test_using_the_screen(project):  # noqa: F811
    root, data = project
    app = SynapseApp(root, data, lambda: wire.ensure_running(root, "--demo"))

    async with app.run_test(size=(120, 36)) as p:

        async def send(text):
            app.query_one(Prompt).set_text(text)
            await p.press("enter")
            await p.pause(0.1)

        def seen():
            return "\n".join(text.plain for _, text in app.lines)

        await send("/goal Ship it")
        await send("/add claude opus 2")
        await wait(p, lambda: len(app.query(Card)) == 2)
        await send("Fix src/auth.py")
        await wait(p, lambda: "T1 is done" in seen())
        assert app.state.goal == "Ship it" and "Fix src/auth.py" in seen()

        code = next(iter(app.state.agents))
        app.query_one(Prompt).set_text(f"/stop {code[-4:]}")
        await p.press("tab")
        assert app.query_one(Prompt).text == f"/stop {code} "
        await p.press("enter")
        await wait(p, lambda: app.state.agents[code].stopped)

        await send("/breif")
        assert app.query_one("#panel").display and "stopped" in str(app.panel_live())
        await p.press("escape")
        assert not app.query_one("#panel").display

        await send("/resume all")
        await wait(p, lambda: not app.state.agents[code].stopped)
        await send("@all What next?")
        await wait(p, lambda: seen().count("Reply from ") == 2 and "no model behind me" in seen())

        await send("/shutdown")
        await send("no")
        assert "Nothing was changed" in seen() and wire.alive(data)
        for line in ("/tasks", "/tasks T1", f"/brief {code[-4:]}", "/files", "/report", "/history", "/history T1", "/approvals", "/help", "/help stop", "/config", "/deps", "/answer 1 x", "/deny x"):
            await send(line)
            assert "did not work" not in seen(), line
        await send("/shutdown")
        await send("y")
        await wait(p, lambda: app.return_value is not None)
    assert app.return_value == "shut down"
    until(lambda: not (data / "address.json").exists())


async def test_the_steps_of_a_prompt_and_replies(project):  # noqa: F811
    root, data = project
    wire.call(data, "config", name="workflow", value="ask")
    app = SynapseApp(root, data, lambda: wire.ensure_running(root, "--demo"))
    async with app.run_test(size=(130, 44)) as p:

        async def send(text):
            app.query_one(Prompt).set_text(text)
            await p.press("enter")
            await p.pause(0.1)

        def seen():
            return "\n".join(text.plain for _, text in app.lines)

        await send("/add claude opus 3")
        await wait(p, lambda: len(app.query(Card)) == 3)
        assert not app.query_one("#asks").display
        await send(f"@{next(iter(app.state.agents))[-4:]} which model are you using")
        await wait(p, lambda: "Reply from " in seen() and "I am a simulated agent, so there is no model behind me. A real agent answers here." in seen())
        assert "in review" not in views.tasks(app.state).plain and not app.state.asks

        await send("Fix src/auth.py and improve src/api.py")
        await wait(p, lambda: any(a.kind == "plan" for a in app.state.approvals.values()))
        assert app.query_one("#asks").display and "! Plan" in views.strip(app.state, app.state.asks["A1"]).plain
        await send("/approvals")
        assert "improve src/api.py" in str(app.panel_live())
        await p.press("escape")
        await send(f"/approve {next(iter(app.state.approvals))}")
        await wait(p, lambda: len(app.state.asks["A1"].tasks) == 2)
        await send("/tasks a1")
        assert all(x in str(app.panel_live()) for x in ("Plan", "Work", "Verify", "Grade", "You", "Learn", "T2", "T3"))
        await p.press("escape")
        await wait(p, lambda: app.state.tasks["T2"].status == "done" and app.state.tasks["T3"].status == "done")
        assert "verified by claude-opus-" in views.ask_view(app.state, app.state.asks["A1"]).plain and " verified T2" in seen()
        for line in ("/tasks", "/history A1", "/history J1", "/tasks J1", "/report", "/brief", "/priority A1 high", "/cancel A1"):
            await send(line)
            assert "did not work" not in seen(), line
        await wait(p, lambda: not app.query_one("#asks").display)


async def test_the_screen_survives_a_crash_of_synapse(project):  # noqa: F811
    from test_service import kill

    root, data = project
    app = SynapseApp(root, data, lambda: wire.ensure_running(root, "--demo"))
    async with app.run_test(size=(100, 30)) as p:
        await p.pause(0.5)
        kill(data)
        app.query_one(Prompt).set_text("Improve docs/guide.md")
        await p.press("enter")
        end = time.monotonic() + 15
        while "T1" not in app.state.tasks:
            assert time.monotonic() < end
            await p.pause(0.05)
        assert not app.trouble
        assert isinstance(views.report(app.state, time.time()), Text)
        await p.press("ctrl+c")
        await p.press("ctrl+c")
    assert app.return_value == "closed"
    assert wire.alive(data)
