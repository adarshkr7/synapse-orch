"""The commands in your terminal, and the questions in a new project."""

import subprocess
import sys

import pytest

from synapse import cli
from synapse.agents import connect
from synapse.host import places, wire

SECRET = "KEY = 'AKIA" + "ABCDEFGHIJKLMNOP'\n"


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8").stdout.strip()


@pytest.fixture
def start(tmp_path, monkeypatch):
    """Run ``synapse`` in a folder of its own, with answers ready. Returns the exit code."""
    root = tmp_path / "my shop"
    root.mkdir()
    monkeypatch.setenv("SYNAPSE_HOME", str(tmp_path / "home"))
    for who in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{who}_NAME", "test")
        monkeypatch.setenv(f"GIT_{who}_EMAIL", "test@example.invalid")
    monkeypatch.chdir(root)
    monkeypatch.setattr(connect, "installed", lambda: ["claude"])
    connected = []
    monkeypatch.setattr(connect.Connector, "connect", lambda self, found: connected.append(found) or ["Claude Code: connected"])
    opened = []
    monkeypatch.setattr(cli, "_interface", lambda root, *extra: opened.append(root) or 0)

    def run(*answers, command=()):
        left = list(answers)

        def answer(question):
            print(question)
            if not left:
                raise EOFError
            return left.pop(0)

        monkeypatch.setattr("builtins.input", answer)
        monkeypatch.setattr(sys, "argv", ["synapse", *command])
        code = cli.main()
        assert not left, f"never asked: {left}"
        return code

    run.root, run.connected, run.opened = root, connected, opened
    return run


def test_a_new_project_from_nothing_to_the_interface(start):
    (start.root / "a.py").write_text("A = 1\n")
    assert start("y", "y", "y", "") == 0
    assert git("ls-files", cwd=start.root) == "a.py" and git("log", "--format=%s", cwd=start.root) == "First version"
    assert start.connected == [["claude"]] and start.opened == [start.root]


def test_no_changes_nothing(start, capsys):
    (start.root / "a.py").write_text("A = 1\n")
    assert start("n") == 1 and not (start.root / ".git").exists()
    assert start("y", "n") == 1 and not git("rev-parse", "--verify", "-q", "HEAD", cwd=start.root)
    assert start() == 130  # nobody there to answer
    assert not start.opened and "Traceback" not in capsys.readouterr().err


def test_a_password_is_not_committed_without_asking(start, capsys):
    (start.root / "a.py").write_text("A = 1\n")
    (start.root / "keys.py").write_text(SECRET)
    assert start("y", "y", "n") == 1
    assert "keys.py" in capsys.readouterr().out and not git("rev-parse", "--verify", "-q", "HEAD", cwd=start.root)
    (start.root / ".gitignore").write_text("keys.py\n")
    assert start("y", "n") == 0
    assert git("ls-files", cwd=start.root).split() == [".gitignore", "a.py"]


def test_very_large_files_can_stay_out(start, monkeypatch):
    (start.root / "a.py").write_text("A = 1\n")
    with open(start.root / "model.bin", "wb") as big:
        big.truncate(51 * 1024 * 1024)
    assert start("y", "y", "y", "n") == 0
    assert git("ls-files", cwd=start.root).split() == [".gitignore", "a.py"]


def test_a_no_to_connecting_is_remembered(start):
    assert start("y", "y", "n") == 0
    assert start() == 0  # no question any more
    assert not start.connected and len(start.opened) == 2
    assert start(command=["connect"]) == 0 and start.connected == [["claude"]]


def test_commands_in_a_folder_that_never_used_synapse(start, capsys):
    for command in ("status", "report", "log", "shutdown"):
        assert start(command=[command]) == 1
    assert "has not been used in this project yet" in capsys.readouterr().err
    for command in ("connect", "disconnect"):
        assert start(command=[command]) == 1
    assert "has no git repository" in capsys.readouterr().err
    assert start(command=["nonsense"]) == 2 and start(command=["log", "x"]) == 2 and start(command=["--version"]) == 0


def test_the_doctor_names_what_is_missing(start, capsys):
    assert start(command=["doctor"]) == 1 and "has no git repository" in capsys.readouterr().out
    git("init", "-q", "-b", "main", cwd=start.root)
    assert start(command=["doctor"]) == 1
    said = " ".join(capsys.readouterr().out.split())
    assert "no commit yet" in said and "No GitHub repository" in said and "No test command is set" in said


def test_numbers_go_on_after_the_records_in_main(start):
    """Someone else used Synapse here, and only the records reached this computer."""
    git("init", "-q", "-b", "main", cwd=start.root)
    for name in ("T3.md", "T12.md", "notes.md"):
        (start.root / ".synapse/tasks").mkdir(parents=True, exist_ok=True)
        (start.root / ".synapse/tasks" / name).write_text("x\n")
    (start.root / ".synapse/asks").mkdir()
    (start.root / ".synapse/asks/A4.md").write_text("x\n")
    git("add", "-A", cwd=start.root)
    git("commit", "-qm", "base", cwd=start.root)
    data = wire.ensure_running(start.root)
    try:
        from test_service import replay, until

        until(lambda: replay(data).next_task > 1)
        assert wire.call(data, "add", text="Do something new")["ask"] == "A5"
        wire.call(data, "config", name="workflow", value="direct")
        until(lambda: (t := replay(data).tasks.get("T13")) and t.ask == "A5")  # nobody plans it any more
        assert wire.call(data, "add", text="Do something else")["task"] == "T14"
        assert start(command=["status"]) == 0 and start(command=["report"]) == 0 and start(command=["log", "--verify"]) == 0
    finally:
        assert start(command=["shutdown"]) == 0
    assert data == places.data_folder(start.root) and not wire.alive(data)


def test_starting_again_while_synapse_still_shuts_down(start, capsys):
    git("init", "-q", "-b", "main", cwd=start.root)
    git("commit", "-q", "--allow-empty", "-m", "base", cwd=start.root)
    data = wire.ensure_running(start.root)
    try:
        for _ in range(3):
            first = wire.address(data)["pid"]
            wire.call(data, "shut_down")  # it needs a moment to end
            assert wire.ensure_running(start.root) == data
            assert wire.address(data)["pid"] != first and wire.call(data, "add", text="more work")["ask"]
    finally:
        assert start(command=["shutdown"]) == 0
    assert "Everything is saved" in capsys.readouterr().out and not wire.alive(data)


def test_the_desktop_command_says_what_is_missing(start, capsys, monkeypatch):
    monkeypatch.setattr(cli.importlib.util, "find_spec", lambda name: None)
    assert start(command=["desktop"]) == 1 and "synapse-orch[desktop]" in capsys.readouterr().err
    for wrong in (["desktop", "x"], ["demo", "--stay"], ["status", "demo"]):
        assert start(command=wrong) == 2


def test_the_window_opens_your_project_the_list_or_the_demo(start, monkeypatch):
    opened = []
    monkeypatch.setitem(sys.modules, "synapse.desktop", type(sys)("synapse.desktop"))
    sys.modules["synapse.desktop"].main = lambda root, demo: opened.append((root, demo)) or 0
    assert start(command=["desktop", "--stay"]) == 0  # no project here
    git("init", "-q", "-b", "main", cwd=start.root)
    assert start(command=["desktop", "--stay"]) == 0 and start(command=["desktop", "demo", "--stay"]) == 0
    assert opened == [(None, False), (start.root, False), (None, True)]


def test_a_window_that_cannot_open_is_reported(start, monkeypatch, capsys):
    monkeypatch.setattr(cli.importlib.util, "find_spec", lambda name: object())
    monkeypatch.setattr(cli.processes, "detached", lambda command, out, folder: subprocess.Popen([sys.executable, "-c", "import sys; sys.exit('no screen here')"], stderr=out))
    assert start(command=["desktop"]) == 1 and "no screen here" in capsys.readouterr().err


@pytest.mark.skipif(sys.platform != "win32", reason="the Start menu of Windows")
def test_entry_in_the_start_menu(start, tmp_path, monkeypatch):
    from synapse.desktop import start_menu

    monkeypatch.setattr(start_menu, "programs", lambda: tmp_path)
    entry = tmp_path / "Synapse.lnk"
    assert start(command=["desktop", "icon"]) == 0 and start(command=["desktop", "icon"]) == 0, "a second time brings it up to date"
    assert start_menu.identity(entry) == start_menu.IDENTITY
    said = entry.read_bytes().decode("utf-16-le", "ignore") + entry.read_bytes()[1:].decode("utf-16-le", "ignore")
    assert "pythonw.exe" in said and "-m synapse desktop" in said and "logo.ico" in said
    with start_menu._Link() as link:  # another program that is called Synapse too
        link.text(start_menu._PROGRAM, sys.executable)
        start_menu._call(link.file, start_menu._SAVE, start_menu.ctypes.c_wchar_p(str(entry)), start_menu.ctypes.c_int(1))
    before = entry.read_bytes()
    assert start(command=["desktop", "icon"]) == 1 and entry.read_bytes() == before
