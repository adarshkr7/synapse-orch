"""Starts a program in the window of another one, which it ends first. Windows only.

A process can belong to one console at a time, so this needs a process of its
own. It lives for less than a second. What to do arrives on stdin, because the
surroundings of an agent may hold keys and a command line can be read by others.
"""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys

from synapse.host import processes

# Leave the other screen, show the cursor, no mouse or paste reports, no colours, an empty screen.
_AS_NEW = "\x1b[?1049l\x1b[?25h\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l\x1b[?1004l\x1b[?2004l\x1b[<u\x1b[0m\x1b[2J\x1b[3J\x1b[H"
_TYPING, _WRITING = 0x1F7, 0x7  # how a new console begins


def part(system: ctypes.WinDLL, name: str) -> int:
    """What is typed into the window, or what it shows. Programs also ask it for its size, so reading must be allowed for both."""
    system.CreateFileW.restype = ctypes.c_void_p
    handle = system.CreateFileW(name, 0xC0000000, 3, None, 3, 0, None)
    if handle in (None, ctypes.c_void_p(-1).value):
        raise OSError(f"{name} could not be opened ({ctypes.get_last_error()})")
    return handle


def main() -> int:
    import msvcrt

    given = json.load(sys.stdin)
    system = ctypes.WinDLL("kernel32", use_last_error=True)
    system.FreeConsole()
    if not system.AttachConsole(given["old"]):
        print(f"its window could not be used again ({ctypes.get_last_error()})", file=sys.stderr)
        return 1
    keys, screen = part(system, "CONIN$"), part(system, "CONOUT$")  # from here on the window stays, whoever ends
    processes.end_but_window(given["old"])
    system.FlushConsoleInputBuffer(ctypes.c_void_p(keys))
    system.SetConsoleMode(ctypes.c_void_p(keys), _TYPING)
    system.SetConsoleMode(ctypes.c_void_p(screen), _WRITING)
    typed, shown = msvcrt.open_osfhandle(keys, os.O_RDONLY | os.O_BINARY), msvcrt.open_osfhandle(screen, os.O_RDWR | os.O_BINARY)
    system.WriteConsoleW(ctypes.c_void_p(screen), _AS_NEW, len(_AS_NEW), ctypes.byref(ctypes.c_uint32()), None)
    new = subprocess.Popen(given["command"], cwd=given["folder"], env=given["env"], stdin=typed, stdout=shown, stderr=shown)
    print(new.pid)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
