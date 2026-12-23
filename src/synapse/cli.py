"""The ``synapse`` command."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import time
from pathlib import Path

from rich.console import Console as Terminal
from rich.text import Text

from synapse import __version__
from synapse.core.log import CorruptLog, EventLog
from synapse.core.state import State
from synapse.host import places, processes, wire

USAGE = """Usage:
  synapse                   open Synapse for this project
  synapse demo              try it with simulated agents: no accounts, no tokens
  synapse desktop [demo]    the same in a window of its own
  synapse desktop icon      add it to the Start menu of Windows, to pin it to the taskbar
  synapse status            print agents and tasks
  synapse report            print the shared report
  synapse log [--verify]    print the history, or check it for damage
  synapse shutdown          stop all agents and Synapse
  synapse connect           connect your coding agents to this project
  synapse disconnect        remove exactly what connect added
  synapse doctor            find problems and how to fix them
  synapse --version | --help"""


def main() -> int:
    for stream in (sys.stdout, sys.stderr):  # Windows consoles may still default to an old character set
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    out = Terminal(highlight=False, soft_wrap=True)
    args = sys.argv[1:]
    known = {"": _open, "demo": _demo, "status": _status, "report": _report, "log": _log, "shutdown": _shutdown, "connect": _connect, "disconnect": _disconnect, "doctor": _doctor, "desktop": _desktop}
    more = {"log": (["--verify"],), "desktop": (["demo"], ["icon"], ["--stay"], ["demo", "--stay"])}  # --stay: this is the window's own process
    if args and args[0] in ("--help", "-h", "help"):
        print(USAGE)
        return 0
    if args and args[0] in ("--version", "-V"):
        print(f"synapse {__version__}")
        return 0
    name = args[0] if args else ""
    if name not in known or args[1:] not in ([], *more.get(name, ())):
        print(USAGE, file=sys.stderr)
        return 2
    try:
        return known[name](out, args[1:])
    except (wire.NotRunning, CorruptLog) as problem:
        print(problem, file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):  # EOFError: a question, but nobody there to answer it
        print()
        return 130


def _interface(root: Path, *extra: str) -> int:
    from synapse.tui.app import SynapseApp

    data = wire.ensure_running(root, *extra)
    how = SynapseApp(root, data, lambda: wire.ensure_running(root, *extra)).run()
    if how == "shut down":
        return _wait_for_end(data)
    if how == "closed":
        print("Agents keep working. Run synapse to come back.")
    return 0


def _open(out: Terminal, args: list[str]) -> int:
    root = places.project_root(Path.cwd())
    if not (root / ".git").exists():
        if input(f"{root} has no git repository, which agents need. Create one? (y/n) ").strip().lower() not in ("y", "yes"):
            print("Nothing was changed. To just look around, run: synapse demo")
            return 1
        subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True)
    if not _first_commit(root):
        return 1
    if not (places.data_folder(root) / "connected.json").exists():
        _offer_to_connect(root)
    return _interface(root)


def _yes(question: str) -> bool:
    return input(f"{question} (y/n) ").strip().lower() in ("y", "yes")


def _first_commit(root: Path) -> bool:
    """Agents work on copies of the last commit, so there has to be one."""

    def git(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace").stdout

    if git("rev-parse", "--verify", "-q", "HEAD").strip():
        return True
    files = [f for f in git("ls-files", "-z", "--others", "--cached", "--exclude-standard").split("\0") if f]
    large = [f for f in files if (root / f).is_file() and (root / f).stat().st_size > 50 * 1024 * 1024]
    if large:
        print("These files are over 50 MB, which GitHub warns about or refuses: " + ", ".join(large[:5]))
        if _yes("Leave them out of the repository, by adding them to .gitignore?"):
            with open(root / ".gitignore", "a", encoding="utf-8", newline="\n") as ignore:
                ignore.write("".join(f"/{f}\n" for f in large))
            files = [f for f in files if f not in large] + [".gitignore"]
    if not _yes(f"This repository has no commit yet, and agents need one to start from. Commit the {len(set(files))} files in {root} now?"):
        print("Nothing was committed. Make the first commit yourself, then run synapse again.")
        return False
    secrets = _secrets_in(root, files)
    if secrets and not _yes("These look like keys or passwords: " + ", ".join(secrets[:5]) + ". Commit them anyway?"):
        print("Nothing was committed. Add those files to .gitignore, then run synapse again.")
        return False
    subprocess.run(["git", "add", "-A"], cwd=root, check=True, capture_output=True)
    done = subprocess.run(["git", "commit", "-q", "--allow-empty", "-m", "First version"], cwd=root, capture_output=True, text=True)
    if done.returncode:
        print(f"git could not commit: {(done.stderr or done.stdout).strip()}", file=sys.stderr)
    return not done.returncode


def _secrets_in(root: Path, files: list[str]) -> list[str]:
    from synapse.host import scan

    found = []
    for name in files:
        path = root / name
        if path.is_file():
            text = path.read_text(encoding="utf-8", errors="replace") if path.stat().st_size < 2_000_000 else ""
            if scan.in_name(name, 0) or scan.in_text(text):
                found.append(name)
    return found


def _offer_to_connect(root: Path) -> None:
    from synapse.agents.adapters import ADAPTERS, ALL
    from synapse.agents.connect import Connector, installed

    found = installed()
    if not found:
        print(f"None of {ALL} was found on this computer. Install one, then run: synapse connect")
        return
    if _yes(f"Connect {', '.join(ADAPTERS[c].NAME for c in found)} to this project? This adds Synapse's hooks and tools to files that git ignores."):
        print("\n".join(Connector(root, places.data_folder(root)).connect(found)))
        input("Press Enter to open Synapse. ")
    else:
        Connector(root, places.data_folder(root)).disconnect()  # remembers the answer; synapse connect does it later


def _project() -> Path:
    root = places.project_root(Path.cwd())
    if not (root / ".git").exists():
        raise wire.NotRunning(f"{root} has no git repository. Run: synapse")
    return root


def _connect(out: Terminal, args: list[str]) -> int:
    from synapse.agents.adapters import ALL
    from synapse.agents.connect import Connector, installed

    root, found = _project(), installed()
    if not found:
        print(f"None of {ALL} was found on this computer.")
        return 1
    print("\n".join(Connector(root, places.data_folder(root)).connect(found)))
    print("Sessions that are already open have to be started again. Then type in them: synapse join")
    return 0


def _disconnect(out: Terminal, args: list[str]) -> int:
    from synapse.agents.connect import Connector

    root = _project()
    gone = Connector(root, places.data_folder(root)).disconnect()
    print(f"Removed Synapse from {', '.join(gone)} in this project." if gone else "Nothing was connected.")
    return 0


def _doctor(out: Terminal, args: list[str]) -> int:
    from synapse.agents.connect import doctor

    root = places.project_root(Path.cwd())
    data = places.data_folder(root)
    settings = _read(data).settings if (data / "events.db").exists() else {}
    found = doctor(root, data, settings)
    for fine, text in found:
        out.print(Text("  ok    " if fine else "  look  ", style="#7ee787" if fine else "#f2cc60") + Text(text))
    return 0 if all(fine for fine, _ in found) else 1


def _demo(out: Terminal, args: list[str]) -> int:
    root = places.home() / "demo"
    root.mkdir(parents=True, exist_ok=True)
    data = wire.ensure_running(root, "--demo")
    if not _read(data).agents:
        for cli in ("claude", "codex", "antigravity", "opencode"):
            wire.call(data, "open", cli=cli)
    return _interface(root, "--demo")


def _desktop(out: Terminal, args: list[str]) -> int:
    """The window gets a process of its own, so that you can go on typing here, or close this terminal."""
    root = places.project_root(Path.cwd())
    if "--stay" in args:
        from synapse.desktop import main as window

        return window(root if "demo" not in args and (root / ".git").exists() else None, "demo" in args)
    if not importlib.util.find_spec("webview"):
        print('The desktop app needs one more package. Install Synapse with it: uv tool install "synapse-orch[desktop]"', file=sys.stderr)
        return 1
    if args == ["icon"]:
        return _icon()
    log = places.home() / "desktop.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "wb") as said:
        window = processes.detached([sys.executable, "-m", "synapse", "desktop", *args, "--stay"], said, Path.cwd())
    try:
        code = window.wait(3)  # long enough to notice that it cannot open
    except subprocess.TimeoutExpired:
        return 0
    if code:
        print(log.read_text(encoding="utf-8", errors="replace").strip()[-2000:], file=sys.stderr)
    return code


def _icon() -> int:
    if sys.platform != "win32":
        print("This is only for Windows. On a Mac, use Synapse.app, see docs/macos.md.", file=sys.stderr)
        return 1
    from synapse.desktop import start_menu

    try:
        start_menu.add()
    except OSError as problem:
        print(f"Could not add Synapse to the Start menu. {problem}", file=sys.stderr)
        return 1
    print("Synapse is in the Start menu now. To pin it: press the Windows key, type Synapse, right-click it, Pin to taskbar.")
    return 0


def _here() -> Path:
    data = places.data_folder(places.project_root(Path.cwd()))
    if not (data / "events.db").exists():
        raise wire.NotRunning("Synapse has not been used in this project yet. Run: synapse")
    return data


def _read(data: Path) -> State:
    """The log is the truth, so this works whether or not Synapse is running."""
    log, state = EventLog(data / "events.db"), State()
    try:
        for event in log.read_verified():
            state.apply(event)
    finally:
        log.close()
    return state


def _status(out: Terminal, args: list[str]) -> int:
    from synapse.tui import views

    data = _here()
    state = _read(data)
    if not wire.alive(data):
        out.print(Text("Synapse is not running. This is how it was left.", style=views.DIM), "\n")
    out.print(views.brief(state, time.time()), "\n\n", views.tasks(state), sep="")
    return 0


def _report(out: Terminal, args: list[str]) -> int:
    from synapse.tui import views

    out.print(views.report(_read(_here()), time.time()))
    return 0


def _log(out: Terminal, args: list[str]) -> int:
    from synapse.tui import views

    log, state, count = EventLog(_here() / "events.db"), State(), 0
    try:
        for event in log.read_verified():
            state.apply(event)
            count += 1
            if not args and (line := views.describe(event, state)):
                out.print(Text(time.strftime("%Y-%m-%d %H:%M  ", time.localtime(event.ts)), style=views.DIM) + line)
    finally:
        log.close()
    if args:
        print(f"The history is complete and unchanged: {count} records.")
    return 0


def _shutdown(out: Terminal, args: list[str]) -> int:
    data = _here()
    if not wire.alive(data):
        print("Synapse is not running.")
        return 0
    wire.call(data, "shut_down")
    return _wait_for_end(data)


def _wait_for_end(data: Path) -> int:
    print("Shutting down. The work of every agent is being saved…", flush=True)
    if not wire.wait_for_end(data):
        print(f"This takes longer than expected. It goes on in the background; see {data / 'service.log'}.")
        return 1
    print("Synapse has shut down. Everything is saved. Run synapse to continue.")
    return 0
