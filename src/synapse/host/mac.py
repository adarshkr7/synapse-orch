"""What only macOS needs. Nothing here does anything on another system. See docs/macos.md."""

from __future__ import annotations

import functools
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
from pathlib import Path

MAC = sys.platform == "darwin"
_SYSTEM = {"/usr/bin", "/bin", "/usr/sbin", "/sbin"}  # all that a program gets that was started from the Finder or the Dock
_USUAL = ("/opt/homebrew/bin", "/usr/local/bin", "~/.local/bin", "~/.opencode/bin")  # Homebrew on Apple Silicon and on Intel, uv, and the CLIs' own installers
_NOT_MINE = {"PWD", "OLDPWD", "SHLVL", "_", "PYTHONHOME", "PYTHONPATH", "PYTHONSTARTUP", "TERM"}  # of that shell, or bad for Synapse's own Python
_MARK = "synapse-surroundings"


def true_path(path: str) -> str:
    """How the disk spells the name of something that exists. macOS finds "Shop" as "shop" too, and only Windows corrects that by itself."""
    try:
        import fcntl

        file = os.open(path, os.O_RDONLY)
        try:
            return fcntl.fcntl(file, fcntl.F_GETPATH, bytes(1024)).rstrip(b"\0").decode() or path  # type: ignore[attr-defined]
        finally:
            os.close(file)
    except (AttributeError, ImportError, OSError, UnicodeDecodeError):
        return path


def terminal() -> str:
    return os.environ.get("SYNAPSE_TERMINAL") or "Terminal"


def notification(title: str, text: str) -> list[str]:
    """The words go in as arguments: a script that reads them from its surroundings spoils accents."""
    return ["osascript", "-e", "on run argv", "-e", "display notification (item 2 of argv) with title (item 1 of argv)", "-e", "end run", title, text]


@functools.cache
def has_tools() -> bool:
    """Are Apple's command line tools there? Without them /usr/bin/git and /usr/bin/cc only open a window that offers to install them."""
    try:
        return subprocess.run(["xcode-select", "-p"], capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def only_a_stub(program: str) -> bool:
    return MAC and os.path.dirname(program) == "/usr/bin" and not has_tools()


# ---- started from the Finder or the Dock ----------------------------------------------------


def settle_in() -> None:
    """Take over what your terminal knows, above all where git and the CLIs are."""
    if not MAC:
        return
    if set(os.environ.get("PATH", "").split(os.pathsep)) <= _SYSTEM | {""}:
        for name, value in _from_your_shell().items():
            if name == "PATH" or (name not in os.environ and name not in _NOT_MINE):
                os.environ[name] = value
    have = [p for p in os.environ.get("PATH", "").split(os.pathsep) if p]
    more = [p for p in map(os.path.expanduser, _USUAL) if p not in have and os.path.isdir(p)]
    os.environ["PATH"] = os.pathsep.join([*have, *more])


def _from_your_shell(wait: float = 10) -> dict[str, str]:
    """Your shell reads its files (.zprofile, .zshrc) and then says what it has. Empty if it does not manage to."""
    shell = os.environ.get("SHELL") or _login_shell()
    say = f"import json,os;print('{_MARK}'+json.dumps(dict(os.environ))+'{_MARK}')"
    command = [shell, "-i", "-l", "-c", shlex.join([sys.executable, "-I", "-S", "-c", say])]
    env = {**os.environ, "TERM": "dumb", "DISABLE_AUTO_UPDATE": "true"}  # the second: "Oh My Zsh" must not stop to ask something
    try:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, start_new_session=True)
    except OSError:
        return {}
    try:
        out = process.communicate(timeout=wait)[0].decode("utf-8", "replace")
        found = json.loads(out.split(_MARK)[1])
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.communicate()
        return {}
    except (IndexError, ValueError):
        return {}
    return {k: v for k, v in found.items() if isinstance(v, str)} if isinstance(found, dict) else {}


def _login_shell() -> str:
    try:
        import pwd

        return pwd.getpwuid(os.getuid()).pw_shell or "/bin/zsh"  # type: ignore[attr-defined]
    except (ImportError, KeyError):
        return "/bin/zsh"


def bundle() -> Path | None:
    """Synapse.app, if this is running in it."""
    return next((p for p in Path(sys.executable).parents if p.suffix == ".app"), None) if MAC else None


def cannot_stay() -> str:
    """The hooks of the CLIs name this app's place, so it must be one that lasts. Says what to do, or nothing."""
    app = bundle()
    if not app:
        return ""
    try:
        fixed = bool(os.statvfs(app).f_flag & os.ST_RDONLY)  # type: ignore[attr-defined]  # a disk image, or the random place macOS runs new downloads from
    except OSError:
        return ""
    if not fixed and "/AppTranslocation/" not in app.as_posix():
        return ""
    return "Drag Synapse into the Applications folder and open it there. The CLIs have to find it in the same place every time."


def missing_tools() -> list[str]:
    """What the app needs and cannot find, in words."""
    git = shutil.which("git")
    return [] if git and not only_a_stub(git) else ["git is missing. Open Terminal, type  xcode-select --install  and click Install in the window that opens."]
