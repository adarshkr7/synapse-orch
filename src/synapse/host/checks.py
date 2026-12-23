"""Running the project's own commands: ``setup`` in a workspace, and ``test`` and ``score`` on one exact commit."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from synapse.host import processes
from synapse.host.workspaces import Workspaces

LIMIT = 30 * 60  # seconds for one command
KEEP = 3000  # characters of output an agent gets to see
_NUMBER = re.compile(r"(?<![\w.])-?\d+(?:\.\d+)?(?:e[+-]?\d+)?%?(?![\w])", re.I)
_COLOUR = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07")


@dataclass
class Result:
    ok: bool
    text: str = ""


class Runner:
    def __init__(self, workspaces: Workspaces, data: Path) -> None:
        self.workspaces, self.data = workspaces, data
        self.test = self.setup = self.score = ""
        self._stop = threading.Event()

    def configure(self, settings: dict[str, str]) -> None:
        self.test, self.setup, self.score = settings.get("test", ""), settings.get("setup", ""), settings.get("score", "")

    def stop(self) -> None:
        """Synapse is shutting down. Whatever is cut off here is simply done again later."""
        self._stop.set()

    def prepare(self, folder: Path) -> Result:
        """The project's own preparation, such as installing packages."""
        if not self.setup:
            return Result(True)
        done = self._run(self.setup, folder)
        return done if done.ok else Result(False, f"The setup command failed: {self.setup}\n{done.text}")

    def place(self, commit: str) -> Path:
        """Put exactly this commit into the check workspace. Ignored files, such as installed packages, stay."""
        ws = self.workspaces
        folder = ws.create(ws.check, commit)
        ws._move(folder, "", commit)
        ws.git("clean", "-q", "-f", "-d", *ws._ours(), cwd=folder)
        return folder

    def try_it(self, folder: Path) -> Result:
        ready = self.prepare(folder)
        if not ready.ok or not self.test:
            return ready
        done = self._run(self.test, folder)
        return done if done.ok else Result(False, f"The tests fail: {self.test}\n{done.text}")

    def measure(self, folder: Path) -> tuple[str, str]:
        """The last number that your score command prints, or why there is none."""
        ready = self.prepare(folder)
        done = self._run(self.score, folder) if ready.ok else ready
        found = _NUMBER.findall(done.text) if done.ok else []
        return (found[-1], "") if found else ("", done.text if not done.ok else f"It printed no number: {done.text[-300:]}")

    def _run(self, command: str, folder: Path) -> Result:
        options = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True}
        out = self.data / "output" / f"{folder.name}.txt"
        out.parent.mkdir(exist_ok=True)
        with open(out, "wb") as file:
            started = time.monotonic()
            process = subprocess.Popen(
                command, shell=True, cwd=folder, stdin=subprocess.DEVNULL, stdout=file, stderr=subprocess.STDOUT, env=clean_environment({"CI": "true"}),
                **options,  # type: ignore[call-overload]
            )  # fmt: skip
            late = False
            while process.poll() is None:
                late = time.monotonic() - started > LIMIT
                if late or self._stop.wait(0.05):
                    processes.end(process.pid)
                    process.wait()
                    break
        if self._stop.is_set():
            raise Stopped
        text = _tail(out)
        return Result(False, f"It took longer than {LIMIT // 60} minutes.\n{text}") if late else Result(process.returncode == 0, text)


class Stopped(Exception):
    pass


def _tail(path: Path) -> str:
    with open(path, "rb") as file:
        file.seek(0, os.SEEK_END)
        file.seek(max(0, file.tell() - 40_000))
        text = _COLOUR.sub("", file.read().decode("utf-8", "replace")).replace("\r\n", "\n").strip()
    return text if len(text) <= KEEP else "…" + text[-KEEP:]


def clean_environment(more: dict[str, str] | None = None) -> dict[str, str]:
    """This process's surroundings without Synapse's own Python, which a project must not pick up by accident."""
    env = dict(os.environ)
    own = env.get("VIRTUAL_ENV", "")
    if own and os.path.normcase(os.path.realpath(own)) == os.path.normcase(os.path.realpath(sys.prefix)):
        del env["VIRTUAL_ENV"]
        mine = os.path.normcase(os.path.realpath(os.path.dirname(sys.executable)))
        env["PATH"] = os.pathsep.join(p for p in env.get("PATH", "").split(os.pathsep) if os.path.normcase(os.path.realpath(p or ".")) != mine)
    return env | (more or {})
