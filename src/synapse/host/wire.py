"""How the parts of Synapse talk: one line of JSON per message, on this computer only.

``address.json`` is written at every start with a new secret. Whoever can read
that file is this user, and nobody else can send requests.
"""

from __future__ import annotations

import asyncio
import json
import socket
import subprocess
import sys
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from synapse.core.kernel import Refused
from synapse.host import places, processes

LIMIT = 16 * 1024 * 1024  # longest message


class NotRunning(Exception):
    pass


def address(data: Path) -> dict[str, Any]:
    try:
        where = json.loads((data / "address.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        where = None
    # After a crash the old address is still there. Windows needs two seconds to refuse it, so look first.
    if not where or not processes.running(where["pid"]):
        raise NotRunning("Synapse is not running for this project.")
    return where


def pack(message: dict[str, Any]) -> bytes:
    return json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"


def _result(line: bytes) -> dict[str, Any]:
    if not line:
        raise NotRunning("Synapse stopped while answering.")
    reply = json.loads(line)
    if "refused" in reply:
        raise Refused(reply["refused"])
    return reply


def call(data: Path, op: str, timeout: float | None = 30, **args: Any) -> dict[str, Any]:
    """One request, one answer. Used by hooks, tools and terminal commands."""
    where = address(data)
    try:
        with socket.create_connection(("127.0.0.1", where["port"]), timeout=5) as s:
            s.settimeout(timeout)
            s.sendall(pack({"secret": where["secret"], "op": op, "args": args}))
            with s.makefile("rb") as f:
                return _result(f.readline())
    except (ConnectionError, TimeoutError, socket.timeout) as error:
        raise NotRunning(f"Synapse did not answer: {error or type(error).__name__}") from None


async def acall(data: Path, op: str, **args: Any) -> dict[str, Any]:
    async for reply in astream(data, op, **args):
        return reply
    raise NotRunning("Synapse stopped while answering.")


async def astream(data: Path, op: str, **args: Any) -> AsyncIterator[dict[str, Any]]:
    """One request, many answers."""
    where = address(data)
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", where["port"], limit=LIMIT)
    except OSError:
        raise NotRunning("Synapse is not running for this project.") from None
    try:
        writer.write(pack({"secret": where["secret"], "op": op, "args": args}))
        await writer.drain()
        while line := await reader.readline():
            yield _result(line)
    except ConnectionError:
        raise NotRunning("Synapse stopped while answering.") from None
    finally:
        writer.close()


def alive(data: Path) -> bool:
    try:
        call(data, "hello", timeout=5)
        return True
    except (NotRunning, Refused):
        return False


def wait_for_end(data: Path, wait: float = 60) -> bool:
    """After a shutdown was asked for. Synapse still saves everything, and closes the windows it opened."""
    try:
        pid = address(data)["pid"]
    except NotRunning:
        return True
    end = time.monotonic() + wait
    while processes.running(pid):
        if time.monotonic() > end:
            return False
        time.sleep(0.05)
    return True


def ensure_running(root: Path, *extra: str, wait: float = 20) -> Path:
    """Start the background process if needed. Returns the project's data folder."""
    data = places.data_folder(root)
    process, again, end = None, 0.0, time.monotonic() + wait
    while time.monotonic() < end:
        try:
            if not call(data, "hello", timeout=5).get("ending"):
                return data
            ended_well = wait_for_end(data)
        except (NotRunning, Refused):
            pass
        else:
            if not ended_well:
                raise NotRunning("Synapse is still shutting down in this project. Try again in a moment.")
            end = time.monotonic() + wait
        ended = process.poll() if process else 0
        if ended:
            break
        if ended == 0 and time.monotonic() > again:  # it leaves with 0 if another one is there: one that is starting, or one that is ending
            process, again = _start(root, data, extra), time.monotonic() + 1
        time.sleep(0.05)
    last = (data / "service.log").read_text(encoding="utf-8", errors="replace").strip().splitlines()[-1:]
    raise NotRunning(f"Synapse could not start. {last[0] if last else ''} See {data / 'service.log'}")


def _start(root: Path, data: Path, extra: tuple[str, ...]) -> subprocess.Popen[bytes]:
    with open(data / "service.log", "ab") as out:
        return processes.detached([sys.executable, "-m", "synapse.host.service", str(root), *extra], out, places.home())
