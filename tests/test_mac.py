"""The parts for macOS, as far as they can be tried without a Mac: with what its programs print, and with stand-ins.

What only a Mac can show is in docs/macos.md. The texts come from Apple's own sources and manuals:
ps.c, print.c and keyword.c of adv_cmds, and pmset.
"""

import importlib.util
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import time
import types
import unicodedata
import zipfile
from pathlib import Path

import pytest

from synapse.agents import connect
from synapse.core import paths
from synapse.host import gate, mac, places, processes
from synapse.host import git as gitlib
from synapse.host.git import Git

ROOT = Path(__file__).parent.parent
POSIX = pytest.mark.skipif(os.name == "nt", reason="needs a system like macOS")


@pytest.fixture
def on_a_mac(monkeypatch):
    """Takes the branches for macOS. ``say`` sets what its programs print."""
    answers, asked = {}, []

    def run(command, **_):
        asked.append(command)
        name = os.path.basename(str(command[0]))
        code, out = answers.get(name, (0, ""))
        return subprocess.CompletedProcess(command, code, out(command) if callable(out) else out, "")

    monkeypatch.setattr(mac, "MAC", True)
    monkeypatch.setattr(processes, "MAC", True)
    monkeypatch.setattr(processes, "os", types.SimpleNamespace(**{**vars(os), "name": "posix", "kill": lambda *_: None}))
    monkeypatch.setattr(processes, "Path", lambda p: types.SimpleNamespace(exists=lambda: False) if str(p) == "/proc/stat" else Path(p))
    monkeypatch.setattr(processes.subprocess, "run", run)
    mac.has_tools.cache_clear()
    yield types.SimpleNamespace(say=lambda name, out, code=0: answers.__setitem__(name, (code, out)), asked=asked)
    mac.has_tools.cache_clear()


# ---- processes ----------------------------------------------------------------------------------

TABLE = """    1     0 /sbin/launchd
  612     1 /System/Applications/Utilities/Terminal.app/Contents/MacOS/Terminal
  700   612 login
  701   700 -zsh
  845   701 /Users/someone/.local/share/claude/versions/2.1.9/a folder with spaces and a long name so that it is cut at eighty columns/claude
  901   845 /bin/zsh
  902   901 /Users/someone/.synapse/bin/synapse-hook-1a2b3c4d
"""


def test_the_cli_above_a_hook_is_found(on_a_mac):
    on_a_mac.say("ps", lambda c: TABLE if "-axwwo" in c else "Ss   Tue Dec 23 09:28:11 2025\n")
    found, start = processes.owner_of(902)
    assert found == 845 and start == 1766482091.0, "not the shell, and the time is read as UTC"
    names = [name for _, name, _ in processes.ancestors(902)]
    assert names == ["synapse-hook-1a2b3c4d", "zsh", "claude", "-zsh", "login", "Terminal", "launchd"]
    assert processes.owner_of(701)[0] == 700, "a login shell is a shell too"
    assert all("ww" in "".join(c) for c in on_a_mac.asked if "-axwwo" in c or "comm=" in "".join(c)), "without it macOS cuts at 79 columns"


def test_one_that_has_ended_is_not_running(on_a_mac):
    on_a_mac.say("ps", "S+   Tue Dec 23 09:28:11 2025\n")
    assert processes.running(77) and processes.running(77, 1766482091.0) and not processes.running(77, 1766482000.0)
    on_a_mac.say("ps", "Z    Tue Dec 23 09:28:11 2025\n")
    assert not processes.running(77)
    on_a_mac.say("ps", "", 1)
    assert processes.running(77) and processes.born(77) == 0.0, "unknown is not gone"


@pytest.mark.parametrize(("said", "battery"), [
    ("Now drawing from 'AC Power'\n -InternalBattery-0 (id=4522083)\t100%; charged; 0:00 remaining present: true\n", False),
    ("Now drawing from 'Battery Power'\n -InternalBattery-0 (id=4522083)\t83%; discharging; 6:12 remaining present: true\n", True),
    ("Now drawing from 'AC Power'\n", False),
])  # fmt: skip
def test_power(on_a_mac, said, battery):
    on_a_mac.say("pmset", said)
    assert processes.on_battery() is battery


def test_a_notification_keeps_its_letters(on_a_mac):
    processes.notify("Synapse", 'Grüße "zitiert" \\ $(x) – 日本')
    command = on_a_mac.asked[-1]
    assert command[0] == "osascript" and command[-2:] == ["Synapse", 'Grüße "zitiert" \\ $(x) – 日本'], "as arguments, never as part of the script"
    assert not any("Grüße" in part for part in command[:-2])


@POSIX
def test_a_window_gets_its_surroundings_and_nothing_else(tmp_path, monkeypatch):
    """The script that Terminal runs. Here it runs without a window."""
    monkeypatch.setenv("SYNAPSE_HIDDEN", "1")
    monkeypatch.setenv("GH_TOKEN", "from your shell")
    out, folder = tmp_path / "out.json", tmp_path / "it's a folder"
    folder.mkdir()
    say = f"import json,os;open({str(out)!r},'w').write(json.dumps([dict(os.environ),os.getcwd(),os.getpid()]))"
    pid = processes.open_terminal([sys.executable, "-c", say], folder, {"PATH": os.environ["PATH"], "KEY": "a 'b'\n$c", "TERM_PROGRAM": "iTerm.app"}, "title", tmp_path / "notes")
    for _ in range(100):
        if out.exists() and out.read_text():
            break
        time.sleep(0.05)
    env, where, really = json.loads(out.read_text())
    assert really == pid, "the CLI itself, not a shell around it"
    assert env["KEY"] == "a 'b'\n$c" and where == str(folder) and "GH_TOKEN" not in env and env.get("TERM_PROGRAM") != "iTerm.app"
    assert [p.name for p in (tmp_path / "notes").iterdir()] == ["pid"], "the script holds values, so it is gone at once"


@POSIX
def test_ending_waits_for_everything_below(tmp_path):
    """A child that does not listen must not survive the one that does."""
    child = "import signal,time;signal.signal(signal.SIGTERM,signal.SIG_IGN);print('ready',flush=True);time.sleep(60)"
    parent = f"import subprocess,sys;p=subprocess.Popen([sys.executable,'-c',{child!r}],stdout=subprocess.PIPE);p.stdout.readline();print(p.pid,flush=True);p.wait()"
    process = subprocess.Popen([sys.executable, "-c", parent], stdout=subprocess.PIPE, text=True)
    below = int(process.stdout.readline())
    processes.end(process.pid)
    assert not processes.running(below) and not processes.running(process.pid)
    process.wait()
    process.stdout.close()


# ---- paths ------------------------------------------------------------------------------------------


def test_an_accent_can_be_written_in_two_ways():
    one, two = unicodedata.normalize("NFC", "grüße/é.py"), unicodedata.normalize("NFD", "grüße/é.py")
    assert one != two and paths.key(one) == paths.key(two) == paths.key(two.upper().replace("SS", "ß"))
    root = "/Users/someone/Café"
    assert paths.normalize(unicodedata.normalize("NFD", root) + "/src/a.py", root) == "src/a.py"
    with pytest.raises(paths.BadPath):
        paths.normalize("/Users/someone/Cafe/src/a.py", root)


def test_no_other_spelling_gets_past_the_gate(tmp_path, monkeypatch):
    monkeypatch.setattr(mac, "MAC", True)
    monkeypatch.setenv("SYNAPSE_HOME", str(tmp_path / "home"))
    root = tmp_path / "Shöp"
    copy = root / ".synapse" / "local" / "worktrees" / "claude-1111"
    copy.mkdir(parents=True)
    guard = gate.Gate(root, lambda *_: {}, None)
    agent = types.SimpleNamespace(workspace=str(copy), code="claude-1111")
    place = lambda path: guard._place(agent, str(path), {})  # noqa: E731
    assert place(copy / "src" / "a.py") == ("own", "src/a.py")
    assert place(str(copy).upper() + "/src/a.py") == ("own", "src/a.py")
    assert place(copy / ".GIT" / "config")[0] == "forbidden" and place(copy / ".Synapse" / "team.md")[0] == "records"
    assert place(tmp_path / "HOME" / "projects" / "x")[0] == "forbidden"
    assert place(unicodedata.normalize("NFD", str(root / "SRC" / "a.py")))[0] == "elsewhere"


@POSIX
def test_nobody_else_can_read_the_data(tmp_path, monkeypatch):
    monkeypatch.setenv("SYNAPSE_HOME", str(tmp_path / "home"))
    folder = places.data_folder(tmp_path)
    assert folder.parent.stat().st_mode & 0o777 == 0o700


# ---- git --------------------------------------------------------------------------------------------


def _git(root, *args):
    done = subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@t", *args], cwd=root, capture_output=True, text=True, encoding="utf-8", check=True)
    return done.stdout.strip()


def test_merging_with_the_git_that_apple_ships(tmp_path, monkeypatch):
    """2.39 cannot be told the base. The way round it has to give the same result, with and without a conflict."""
    _git(tmp_path, "init", "-q", "-b", "main")

    def commit(name, **files):
        for file, text in files.items():
            (tmp_path / f"{file}.txt").write_text(text, encoding="utf-8", newline="\n")
        _git(tmp_path, "add", "-A")
        _git(tmp_path, "commit", "-q", "-m", name)
        return _git(tmp_path, "rev-parse", "HEAD")

    lines = [f"{i}\n" for i in range(20)]
    base = commit("base", a="".join(lines), b="one\n")
    ours = commit("ours", a="".join(["changed\n", *lines[1:]]), b="mine\n")
    _git(tmp_path, "checkout", "-q", "--orphan", "other")
    theirs = commit("theirs", a="".join([*lines[:-1], "changed\n"]), b="one\n", c="new\n")
    clash = commit("clash", b="yours\n")
    git = Git(tmp_path)
    try:
        for other, conflicts in ((theirs, []), (clash, ["b.txt"])):
            found = []
            for version in ((2, 50), (2, 39)):
                if version >= (2, 40) and gitlib.version() < (2, 40):
                    continue
                with monkeypatch.context() as m:
                    m.setattr(gitlib, "version", lambda v=version: v)
                    commit_, files = git.merge(ours, other, "both", base=base, parents=False)
                assert files == conflicts
                found.append(_git(tmp_path, "show", f"{commit_}:a.txt") + _git(tmp_path, "show", f"{commit_}:c.txt"))
            assert len(set(found)) == 1 and found[0].count("changed") == 2
    finally:
        git.close()


def test_apples_stand_ins_are_not_taken_for_tools(on_a_mac, monkeypatch):
    """Without the command line tools, /usr/bin/git and /usr/bin/cc open a window each time they are run."""
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}" if name in ("git", "cc", "clang") else None)
    on_a_mac.say("xcode-select", "", 2)
    assert gitlib.version() == () and connect._compiler() == [] and "xcode-select --install" in mac.missing_tools()[0]
    assert {os.path.basename(c[0]) for c in on_a_mac.asked} == {"xcode-select"}, "nothing else may be run"
    mac.has_tools.cache_clear()
    on_a_mac.say("xcode-select", "/Library/Developer/CommandLineTools\n")
    assert connect._compiler() == ["/usr/bin/cc"] and not mac.missing_tools()


# ---- started from the Finder ---------------------------------------------------------------------------


@POSIX
def test_the_finder_start_learns_from_your_shell(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".local/bin").mkdir(parents=True)
    shell = tmp_path / "shell"  # like zsh -i -l -c: talks a little, reads its files, then runs the command
    shell.write_text('#!/bin/sh\necho "Welcome!"\nexport PATH="/somewhere/bin:$PATH" SYNAPSE_TERMINAL=iTerm PYTHONPATH=/bad KEPT=no\n[ "$1 $2 $3" = "-i -l -c" ] || exit 9\neval "$4"\n')
    shell.chmod(0o700)
    monkeypatch.setattr(mac, "MAC", True)
    for name, value in {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "SHELL": str(shell), "HOME": str(home), "KEPT": "yes"}.items():
        monkeypatch.setenv(name, value)
    for name in ("SYNAPSE_TERMINAL", "PYTHONPATH"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    mac.settle_in()
    here = os.environ["PATH"].split(":")
    assert here[0] == "/somewhere/bin" and str(home / ".local/bin") in here and here.count("/usr/bin") == 1
    assert mac.terminal() == "iTerm" and "PYTHONPATH" not in os.environ and os.environ["KEPT"] == "yes"
    shell.write_text("#!/bin/sh\nsleep 30\n")
    begin = time.monotonic()
    assert mac._from_your_shell(0.5) == {} and time.monotonic() - begin < 5, "a shell that hangs does not stop the app"
    shell.write_text("#!/bin/sh\necho nothing useful\n")
    assert mac._from_your_shell() == {}


def test_an_app_that_cannot_stay_is_told_so(monkeypatch):
    monkeypatch.setattr(mac, "MAC", True)
    monkeypatch.setattr(os, "ST_RDONLY", 1, raising=False)
    disk = types.SimpleNamespace(f_flag=1)
    monkeypatch.setattr(os, "statvfs", lambda _: disk, raising=False)
    inside = "/Contents/Resources/python/bin/python3.13"
    monkeypatch.setattr(sys, "executable", "/Users/someone/.local/share/uv/tools/synapse-orch/bin/python")
    assert mac.bundle() is None and mac.cannot_stay() == ""
    monkeypatch.setattr(sys, "executable", "/Volumes/Synapse/Synapse.app" + inside)
    assert "Applications" in mac.cannot_stay()
    disk.f_flag = 0
    monkeypatch.setattr(sys, "executable", "/private/var/folders/x/T/AppTranslocation/1-2/d/Synapse.app" + inside)
    assert "Applications" in mac.cannot_stay()
    monkeypatch.setattr(sys, "executable", "/Applications/Synapse.app" + inside)
    assert mac.cannot_stay() == "" and mac.bundle() == Path("/Applications/Synapse.app")


# ---- the window ------------------------------------------------------------------------------------------


@pytest.fixture
def window_part(monkeypatch):
    """synapse.desktop.mac with stand-ins for Apple's parts, which exist only there."""

    class Anything:
        def __init__(self, name="x"):
            self._name, self.calls = name, []

        def __getattr__(self, name):
            if name.startswith("__"):
                raise AttributeError(name)
            if name.startswith(("NSEventModifierFlag", "NSWindowStyleMask")):
                return {"Command": 1 << 20, "Shift": 1 << 17, "Option": 1 << 19, "Control": 1 << 18, "FullScreen": 1 << 14}[re.sub("NSEventModifierFlag|NSWindowStyleMask", "", name)]
            found = Anything(name)
            setattr(self, name, found)
            return found

        def __call__(self, *args):
            made = Anything(self._name)
            self.calls.append((args, made))
            return made

    class NSObject:
        @classmethod
        def alloc(cls):
            return cls()

        def init(self):
            return self

    class Theirs(NSObject):
        def webView_decidePolicyForNavigationAction_decisionHandler_(self, view, action, handler):
            handler("pywebview decides")

    appkit = Anything("AppKit")
    appkit.NSObject = NSObject
    browser = types.SimpleNamespace(BrowserDelegate=Theirs, instances={})
    later = []
    parts = {
        "AppKit": appkit, "WebKit": types.SimpleNamespace(WKNavigationActionPolicyCancel="no"),
        "objc": types.SimpleNamespace(super=super, python_method=lambda f: f),
        "PyObjCTools": types.SimpleNamespace(AppHelper=types.SimpleNamespace(callAfter=lambda f, *a: later.append((f, a)))),
        "webview": types.ModuleType("webview"), "webview.platforms": types.ModuleType("webview.platforms"),
        "webview.platforms.cocoa": types.SimpleNamespace(BrowserView=browser),
    }  # fmt: skip
    for name, part in parts.items():
        monkeypatch.setitem(sys.modules, name, part)
    monkeypatch.delitem(sys.modules, "synapse.desktop.mac", raising=False)
    import importlib

    part = importlib.import_module("synapse.desktop.mac")
    yield types.SimpleNamespace(part=part, appkit=appkit, browser=browser, later=later, Anything=Anything)
    sys.modules.pop("synapse.desktop.mac", None)


def test_the_window_never_leaves_the_app(window_part):
    stay = window_part.part.SynapseNavigation.alloc().init()
    said = []

    def go(address):
        url = types.SimpleNamespace(absoluteString=lambda: address) if address else None
        stay.webView_decidePolicyForNavigationAction_decisionHandler_(None, types.SimpleNamespace(request=lambda: types.SimpleNamespace(URL=lambda: url)), said.append)
        return said.pop()

    assert go("http://127.0.0.1:5000/token/") == "no", "nothing before it knows its own address"
    stay.home = "http://127.0.0.1:5000/token/"
    assert go("http://127.0.0.1:5000/token/index.html") == "pywebview decides"
    for address in ("https://example.com/", "http://127.0.0.1:5000/", "file:///etc/passwd", "javascript:1", "about:blank", "", None):
        assert go(address) == "no", address


def test_the_menu_bar(window_part):
    part = window_part.part
    window_part.browser.instances["w"] = types.SimpleNamespace(webview=window_part.Anything("web"))
    kept = part.prepare(types.SimpleNamespace(uid="w"), "http://127.0.0.1:1/x/")
    assert kept[0].home.endswith("/x/") and len(kept) == 2
    for work, args in window_part.later:
        work(*args)
    keys = {(key, *more): action for _, entries in part.MENUS for _, action, key, *more in entries if key}
    assert {k[0]: a for k, a in keys.items() if len(k) == 1} | {} == {
        ",": "showSettings:", "h": "hide:", "q": "terminate:", "n": "newWindow:", "w": "performClose:", "z": "undo:", "Z": "redo:", "x": "cut:", "c": "copy:",
        "v": "paste:", "a": "selectAll:", "0": "zoomNormal:", "+": "zoomIn:", "-": "zoomOut:", "m": "performMiniaturize:", "?": "showHelp:",
    }  # fmt: skip
    assert len(keys) == sum(bool(e[2]) for _, entries in part.MENUS for e in entries), "no key twice"
    for action in part.OURS:
        assert hasattr(part.SynapseActions, action.replace(":", "_")), action


def test_what_the_menu_presses_is_in_the_page(window_part):
    page = (ROOT / "src/synapse/desktop/page/main.js").read_text(encoding="utf-8")
    for label in ("Settings", "Help"):
        assert re.search(rf'button\("{label}",.*small: true', page), f"the menu bar looks for a button called {label}"
        assert f'aria-label="{label}"' in window_part.part.press(label)


def test_a_change_in_pywebview_does_not_stop_the_app(window_part, capsys):
    assert window_part.part.tell(lambda: window_part.part.prepare(types.SimpleNamespace(uid="unknown"), "x")) is None
    assert "KeyError" in capsys.readouterr().err


def test_a_window_comes_to_the_front(on_a_mac):
    assert processes.show_window(1) is True and on_a_mac.asked[-1][:2] == ["open", "-a"]


def test_full_screen_is_not_remembered_as_a_size(window_part):
    frame = types.SimpleNamespace(size=types.SimpleNamespace(width=1100.0, height=700.0))
    window = lambda mask: types.SimpleNamespace(styleMask=lambda: mask, frame=lambda: frame)  # noqa: E731
    assert window_part.part.size(window(15)) == [1100, 700] and window_part.part.size(window(15 | 1 << 14)) is None


# ---- the app, and the zip for somebody else's Mac ----------------------------------------------------


def tool(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_app_says_what_macos_wants_to_know():
    about = tool(ROOT / "packaging/macos/build.py").about("1.2.3")
    assert plistlib.loads(plistlib.dumps(about)) == about
    assert about["CFBundleExecutable"] == about["CFBundleName"] == "Synapse" and about["LSMinimumSystemVersion"] == "13.3"
    assert about["CFBundleIdentifier"] in (ROOT / "packaging/macos/handover/check.sh").read_text(encoding="utf-8"), "it removes what macOS keeps under this name"



def test_the_zip_refuses_to_say_who_made_it(tmp_path, monkeypatch):
    made = tool(ROOT / "packaging/macos/handover.py")
    folder = tmp_path / "project"
    (folder / "src").mkdir(parents=True)
    (folder / "packaging/macos/handover").mkdir(parents=True)
    for name in ("START-HERE.html", "check.sh"):
        (folder / "packaging/macos/handover" / name).write_bytes(b"hello\r\n")
    (folder / "src/a.py").write_text("x = 'you@example.invalid'")
    (folder / "src/.env").write_text("SECRET=1")
    monkeypatch.setattr(made, "ROOT", folder)
    monkeypatch.setattr(made, "yours", lambda: {b"rahul", b"c:/users/rahul"})
    made.main(tmp_path)
    with zipfile.ZipFile(tmp_path / "Synapse-Mac-Test.zip") as zipped:
        names = {n.split("/", 1)[1] for n in zipped.namelist()}
        assert {n for n in names if "handover" not in n} == {"START-HERE.html", "check.sh", "version.txt", "project/src/a.py"}
        assert zipped.read("Synapse-Mac-Test/check.sh") == b"hello\n", "bash on a Mac does not read Windows line ends"
        assert zipped.getinfo("Synapse-Mac-Test/check.sh").external_attr >> 16 == 0o100755
    for bad in ("# by Rahul", "C:/Users/Rahul/x", "mail someone@" + "real-company.com"):
        (folder / "src/a.py").write_text(bad)
        with pytest.raises(SystemExit, match="src/a.py"):
            made.main(tmp_path)


@POSIX
@pytest.mark.skipif(not shutil.which("bash"), reason="there is no bash here")
def test_the_result_does_not_say_whose_mac_it_is(tmp_path):
    script = (ROOT / "packaging/macos/handover/check.sh").read_text(encoding="utf-8").replace('\nmain "$@"\n', "\nprivate_words; scrub\n")
    (tmp_path / "check.sh").write_text(script)
    for name, says in {"id": '[ "$1" = -F ] && echo "Ana Maria O\'Neil (Work)" || echo ana.m', "scutil": 'echo "Ana\'s Mac"', "hostname": "echo anas-mac"}.items():
        (tmp_path / name).write_text(f"#!/bin/sh\n{says}\n")
        (tmp_path / name).chmod(0o755)
    text = "/Users/ana.m/x /private/var/ana.m ana.m,ana.m anagram Maria anas-mac.local Ana's Mac a.b@c.example 12 passed"
    done = subprocess.run(["bash", str(tmp_path / "check.sh")], input=text, capture_output=True, text=True, env={"HOME": "/Users/ana.m", "PATH": f"{tmp_path}:/usr/bin:/bin"})
    assert done.stdout == "~/x /private/var/<user> <user>,<user> anagram <name> <computer>.local <computer> <address> 12 passed", done.stderr
