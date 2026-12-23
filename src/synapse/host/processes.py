"""Things about processes, windows and power that differ between systems."""

from __future__ import annotations

import calendar
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import IO, Any

from synapse.host import mac
from synapse.host.places import write_private

WINDOWS, MAC = os.name == "nt", sys.platform == "darwin"
QUIET: dict[str, Any] = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
_SHELLS = {"cmd", "powershell", "pwsh", "bash", "sh", "zsh", "dash", "fish", "conhost", "synapse-hook", "python", "python3", "env"}
# Your shell may set more in a new window than Synapse has, such as your GitHub login, which agents do not get.
_ONLY_THE_WINDOW = """for name in $(env | sed -n 's/^\\([A-Za-z_][A-Za-z0-9_]*\\)=.*/\\1/p'); do
case $name in PWD|SHLVL|_|TERM*|COLORTERM|ITERM_*|LANG|LC_*|COLUMNS|LINES|DISPLAY|WAYLAND_DISPLAY|__CF*|XPC_*) ;; *) unset "$name" ;; esac
done"""
_OF_THE_WINDOW = {"PWD", "OLDPWD", "SHLVL", "_", "TERM", "TERM_PROGRAM", "TERM_PROGRAM_VERSION", "TERM_SESSION_ID", "ITERM_SESSION_ID", "COLORTERM", "COLUMNS", "LINES", "TMUX", "TMUX_PANE", "__CFBundleIdentifier", "XPC_SERVICE_NAME"}


class OnlyOne:
    """A file lock that the system frees by itself when the process ends, however it ends."""

    def __init__(self, path: Path) -> None:
        self._file = open(path, "a+b")  # noqa: SIM115  (kept open for as long as the process lives)

    def take(self) -> bool:
        try:
            if os.name == "nt":
                import msvcrt

                self._file.seek(0)
                msvcrt.locking(self._file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False


# ---- which processes are there ---------------------------------------------------------


def _open(pid: int, rights: int) -> tuple[Any, Any]:
    import ctypes

    kernel = ctypes.WinDLL("kernel32")
    kernel.OpenProcess.restype = ctypes.c_void_p
    return kernel, kernel.OpenProcess(rights, False, pid)


def running(pid: int, born: float = 0.0) -> bool:
    """Is it there? With ``born``, is it still the same one? Systems use a number again after a while."""
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        kernel, handle = _open(pid, 0x00100000)  # SYNCHRONIZE
        if not handle:
            return False
        try:
            there = kernel.WaitForSingleObject(ctypes.c_void_p(handle), 0) == 0x102  # still running
        finally:
            kernel.CloseHandle(ctypes.c_void_p(handle))
    else:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            pass
        state, now = _look(pid)  # one that has ended stays in the list until its parent has asked how
        return state[:1] not in ("Z", "X") and (not born or not now or abs(now - born) < 2)
    if there and born:
        now = globals()["born"](pid)
        return not now or abs(now - born) < 2
    return there


def _look(pid: int) -> tuple[str, float]:
    """(state, start) on Linux and macOS. A state that begins with Z has ended already. Empty and 0 if nothing can be found out."""
    try:
        if Path("/proc/stat").exists():
            boot = next(float(line.split()[1]) for line in Path("/proc/stat").read_text().splitlines() if line.startswith("btime"))
            fields = Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()
            return fields[0], boot + int(fields[19]) / os.sysconf("SC_CLK_TCK")
        out = subprocess.run(["ps", "-o", "stat=,lstart=", "-p", str(pid)], capture_output=True, text=True, env={**os.environ, "LC_ALL": "C", "TZ": "UTC0"}).stdout
        state, _, start = out.strip().partition(" ")
        return state, float(calendar.timegm(time.strptime(start.strip()))) if start else 0.0
    except (OSError, ValueError, StopIteration, IndexError):
        return "", 0.0


def born(pid: int) -> float:
    """When the process started, or 0 if that cannot be found out."""
    if os.name != "nt":
        return _look(pid)[1]
    import ctypes

    kernel, handle = _open(pid, 0x1000)  # QUERY_LIMITED_INFORMATION
    if not handle:
        return 0.0
    times = [ctypes.c_uint64() for _ in range(4)]
    ok = kernel.GetProcessTimes(ctypes.c_void_p(handle), *(ctypes.byref(t) for t in times))
    kernel.CloseHandle(ctypes.c_void_p(handle))
    return times[0].value / 1e7 - 11644473600 if ok else 0.0


def _table() -> dict[int, tuple[int, str]]:
    """pid -> (parent, name) of every process."""
    if os.name != "nt":
        out = subprocess.run(["ps", "-axwwo", "pid=,ppid=,comm="], capture_output=True, text=True, errors="replace").stdout  # ww: macOS cuts long paths
        rows = (line.split(None, 2) for line in out.splitlines())
        return {int(r[0]): (int(r[1]), os.path.basename(r[2])) for r in rows if len(r) == 3}
    import ctypes
    from ctypes import wintypes

    class Entry(ctypes.Structure):
        _fields_ = [
            ("size", wintypes.DWORD), ("usage", wintypes.DWORD), ("pid", wintypes.DWORD), ("heap", ctypes.c_void_p), ("module", wintypes.DWORD),
            ("threads", wintypes.DWORD), ("parent", wintypes.DWORD), ("priority", ctypes.c_long), ("flags", wintypes.DWORD), ("name", ctypes.c_wchar * 260),
        ]  # fmt: skip

    kernel = ctypes.WinDLL("kernel32")
    kernel.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    snapshot = ctypes.c_void_p(kernel.CreateToolhelp32Snapshot(2, 0))
    entry, found = Entry(), {}
    entry.size = ctypes.sizeof(Entry)
    more = kernel.Process32FirstW(snapshot, ctypes.byref(entry))
    while more:
        found[entry.pid] = (entry.parent, entry.name)
        more = kernel.Process32NextW(snapshot, ctypes.byref(entry))
    kernel.CloseHandle(snapshot)
    return found


def ancestors(pid: int) -> list[tuple[int, str, float]]:
    """(pid, name, born) from the process itself upwards."""
    table, found, last = _table(), [], float("inf")
    while pid in table and pid not in {p for p, _, _ in found}:
        start = born(pid)
        if start and start > last + 2:  # the real parent is gone and its number was used again
            break
        last = start or last
        found.append((pid, table[pid][1], start))
        pid = table[pid][0]
    return found


def owner_of(pid: int) -> tuple[int, float]:
    """The CLI that ran this hook: the first process above it that is not a shell."""
    for found, name, start in ancestors(pid):
        plain = name.lower().removesuffix(".exe").removeprefix("-")  # a login shell is called "-zsh"
        if not plain.startswith("synapse-hook") and plain.split(".")[0].rstrip("0123456789") not in _SHELLS:
            return found, start
    return 0, 0.0


def family(pid: int, leave: tuple[str, ...] = ()) -> list[int]:
    """The process and everything it started, without programs of these names.

    A program keeps the number of its parent when that has ended, and the system gives the number to someone else.
    So only what began after its parent is a child. Otherwise a stranger's program could be ended.
    """
    table, start = _table(), {pid: born(pid)}
    todo = [pid] if start[pid] else []  # it has ended already, and its number may mean nothing any more
    while todo:
        one = todo.pop()
        for p, (parent, name) in table.items():
            if parent == one and p not in start and p != os.getpid() and name.lower() not in leave:
                began = born(p)
                if began and began >= start[one] - (0 if os.name == "nt" else 2):  # elsewhere the clock counts seconds
                    start[p] = began
                    todo.append(p)
    return list(start)


def _end_all(pids: list[int]) -> None:
    subprocess.run(["taskkill", "/F", *(x for one in pids for x in ("/PID", str(one)))], capture_output=True, **QUIET)


def end(pid: int) -> None:
    """End a process and everything it started."""
    all_of_them = family(pid)
    if os.name == "nt":
        _end_all(all_of_them)
        return
    for kind in (signal.SIGTERM, signal.SIGKILL):
        for one in all_of_them:
            try:
                os.kill(one, kind)
            except (ProcessLookupError, PermissionError):
                pass
        for _ in range(20):
            all_of_them = [one for one in all_of_them if running(one)]
            if not all_of_them:
                return
            time.sleep(0.1)


def end_but_window(pid: int) -> None:
    """Windows only: the same, but its window stays open for someone else. The window is a process too, started by the first program in it."""
    _end_all(family(pid, leave=("conhost.exe", "openconsole.exe")))


# ---- windows ---------------------------------------------------------------------------------


def open_terminal(command: list[str], folder: Path, env: dict[str, str], title: str, notes: Path, small: bool = False) -> int:
    """Run a command in a new terminal window that you can see and use. ``small``: minimised, or behind the others. Returns its process."""
    if os.name == "nt":
        info = subprocess.STARTUPINFO()
        info.lpTitle = title
        if small:
            info.dwFlags, info.wShowWindow = subprocess.STARTF_USESHOWWINDOW, 7  # minimised, and what you are typing stays where it is
        kind = subprocess.CREATE_NO_WINDOW if "SYNAPSE_HIDDEN" in os.environ else subprocess.CREATE_NEW_CONSOLE  # tests must not disturb whoever sits at the screen
        return subprocess.Popen(command, cwd=folder, env=env, creationflags=kind, startupinfo=info).pid
    notes.mkdir(parents=True, exist_ok=True)
    pid_file, script = notes / "pid", notes / "start.command"  # macOS opens this ending in a terminal
    pid_file.unlink(missing_ok=True)
    kept = "\n".join(f"export {k}={shlex.quote(v)}" for k, v in env.items() if k.isidentifier() and k not in _OF_THE_WINDOW)
    lines = ["#!/bin/sh", 'rm -f -- "$0"', _ONLY_THE_WINDOW, kept, f"cd {shlex.quote(str(folder))} || exit 1", f"echo $$ > {shlex.quote(str(pid_file))}", f"exec {shlex.join(command)}"]
    write_private(script, "\n".join(lines) + "\n")  # the surroundings may hold keys, so nobody else can read it, and it removes itself
    script.chmod(0o700)
    apart: dict[str, Any] = {"start_new_session": True, "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if "SYNAPSE_HIDDEN" in os.environ:  # tests must not disturb whoever sits at the screen
        subprocess.Popen(["/bin/sh", str(script)], **apart)
    elif MAC:
        opened = subprocess.run(["open", *(["-g"] if small else []), "-a", mac.terminal(), str(script)], capture_output=True, text=True, errors="replace")
        if opened.returncode:
            raise OSError(f"{mac.terminal()} could not be opened: {opened.stderr.strip()[-300:]}")
    else:
        for name, args in ((os.environ.get("SYNAPSE_TERMINAL", ""), ["-e"]), ("x-terminal-emulator", ["-e"]), ("gnome-terminal", ["--"]), ("konsole", ["-e"]), ("xterm", ["-e"])):
            if name and shutil.which(name):
                subprocess.Popen([name, *args, str(script)], **apart)
                break
        else:
            raise OSError("no terminal program was found. Set SYNAPSE_TERMINAL to the one you use")
    for _ in range(300):  # a terminal that was not open yet takes a while
        if pid_file.exists() and (text := pid_file.read_text().strip()):
            return int(text)
        time.sleep(0.1)
    script.unlink(missing_ok=True)
    raise OSError("the terminal window did not open")


def same_window(command: list[str], folder: Path, env: dict[str, str], old: int) -> int:
    """Windows only: end a program and run another one in its window. Returns the new process."""
    given = json.dumps({"old": old, "command": command, "folder": str(folder), "env": env})
    done = subprocess.run([sys.executable, "-m", "synapse.host.same_window"], input=given, capture_output=True, text=True, encoding="utf-8", timeout=30, **QUIET)
    if done.returncode or not done.stdout.strip().isdigit():
        raise OSError(done.stderr.strip()[-300:])
    return int(done.stdout)


def type_into(pid: int, line: str) -> bool:
    """Windows only: type a line into a window that Synapse opened. False if it did not get there."""
    done = subprocess.run([sys.executable, "-m", "synapse.host.type_into", str(pid)], input=line, capture_output=True, text=True, encoding="utf-8", timeout=30, **QUIET)
    return done.returncode == 0


def show_window(pid: int) -> bool:
    """Bring the terminal of an agent to the front. False if this system or this terminal cannot do that."""
    if os.name == "nt":
        done = subprocess.run([sys.executable, "-m", "synapse.host.show_window", str(pid)], capture_output=True, timeout=30, **QUIET)
        return done.returncode == 0
    if MAC:  # to find the right window, Synapse would need the permission to control other programs
        return subprocess.run(["open", "-a", mac.terminal()], capture_output=True).returncode == 0
    return False


def detached(command: list[str], out: IO[bytes], folder: Path) -> subprocess.Popen[bytes]:
    """Start a program that goes on when this terminal is closed."""
    options: dict[str, Any] = {"stdin": subprocess.DEVNULL, "stdout": out, "stderr": out, "cwd": str(folder)}
    if os.name != "nt":
        return subprocess.Popen(command, start_new_session=True, **options)
    flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    try:
        return subprocess.Popen(command, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **options)
    except OSError:  # this terminal does not let programs outlive it
        return subprocess.Popen(command, creationflags=flags, **options)


# ---- the desktop -------------------------------------------------------------------------------


def notify(title: str, text: str) -> None:
    """A desktop notification. If the system has none, nothing happens."""
    try:
        if os.name == "nt":
            script = (
                "[void][Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime];"
                "$x=[Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent(1);$t=$x.GetElementsByTagName('text');"
                "[void]$t.Item(0).AppendChild($x.CreateTextNode($env:SYNAPSE_TITLE));[void]$t.Item(1).AppendChild($x.CreateTextNode($env:SYNAPSE_TEXT));"
                "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe')"
                ".Show([Windows.UI.Notifications.ToastNotification]::new($x))"
            )
            command = ["powershell", "-NoProfile", "-NonInteractive", "-Command", script]
        elif MAC:
            command = mac.notification(title, text)
        else:
            command = ["notify-send", "--app-name=Synapse", title, text]
        env = {**os.environ, "SYNAPSE_TITLE": title, "SYNAPSE_TEXT": text}
        subprocess.run(command, env=env, capture_output=True, timeout=20, **QUIET)
    except (OSError, subprocess.SubprocessError):
        pass


def on_battery() -> bool:
    try:
        if os.name == "nt":
            import ctypes

            status = (ctypes.c_ubyte * 12)()
            return bool(ctypes.windll.kernel32.GetSystemPowerStatus(status)) and status[0] == 0
        if MAC:
            return "Battery Power" in subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=10).stdout
        online = [p.read_text().strip() for p in Path("/sys/class/power_supply").glob("A*/online")]
        return bool(online) and "1" not in online
    except (OSError, subprocess.SubprocessError):
        return False


class KeepAwake:
    """Keeps the computer from falling asleep by itself. Closing the lid still works as usual."""

    def __init__(self) -> None:
        self.on = False
        self._process: subprocess.Popen[bytes] | None = None
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None

    def set(self, on: bool) -> None:
        if on == self.on:
            return
        self.on = on
        if os.name == "nt":  # Windows ties this to the thread that asked
            if on:
                self._wake.clear()
                self._thread = threading.Thread(target=self._hold, daemon=True)
                self._thread.start()
            else:
                self._wake.set()
        elif on:
            command = ["caffeinate", "-i", "-w", str(os.getpid())] if MAC else ["systemd-inhibit", "--what=idle:sleep", "--who=Synapse", "--why=Agents are working", "sleep", "infinity"]
            try:
                self._process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError:
                self._process = None
        elif self._process:
            self._process.terminate()
            self._process.wait()
            self._process = None

    def _hold(self) -> None:
        import ctypes

        ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)  # keep the system awake until further notice
        self._wake.wait()
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)


__all__ = ["KeepAwake", "OnlyOne", "ancestors", "born", "detached", "end", "notify", "on_battery", "open_terminal", "owner_of", "running"]
