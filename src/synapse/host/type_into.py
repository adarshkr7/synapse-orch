"""Types one line into the window of a program. Windows only.

Only for a window that Synapse opened itself, and only for "synapse join".
Enter is pressed when the line can be read on the screen, so that it can never
answer a question that happens to be there. Like same_window.py, this needs a
process of its own. The line arrives on stdin.
"""

from __future__ import annotations

import ctypes
import re
import sys
import time

from synapse.host.same_window import part


class _Key(ctypes.Structure):
    _fields_ = [
        ("down", ctypes.c_int32), ("repeat", ctypes.c_uint16), ("key", ctypes.c_uint16), ("scan", ctypes.c_uint16),
        ("character", ctypes.c_wchar), ("control", ctypes.c_uint32),
    ]  # fmt: skip


class _Record(ctypes.Structure):
    _fields_ = [("kind", ctypes.c_uint16), ("key", _Key)]


class _Screen(ctypes.Structure):
    _fields_ = [(n, ctypes.c_int16) for n in ("width", "height", "x", "y")] + [("colours", ctypes.c_uint16)] + [(n, ctypes.c_int16) for n in ("left", "top", "right", "bottom", "most_x", "most_y")]


def _press(system: ctypes.WinDLL, keys: ctypes.c_void_p, characters: str) -> None:
    for c in characters:
        code = 0x0D if c == "\r" else ctypes.windll.user32.VkKeyScanW(ctypes.c_wchar(c)) & 0xFF
        for down in (1, 0):
            system.WriteConsoleInputW(keys, ctypes.byref(_Record(1, _Key(down, 1, code, 0, c, 0))), 1, ctypes.byref(ctypes.c_uint32()))


def _shown(system: ctypes.WinDLL, screen: ctypes.c_void_p) -> str:
    """The visible text without spaces, because a narrow window breaks lines."""
    s = _Screen()
    system.GetConsoleScreenBufferInfo(screen, ctypes.byref(s))
    wide, rows = s.right - s.left + 1, []
    for y in range(s.top, s.bottom + 1):
        row = ctypes.create_unicode_buffer(wide + 1)
        system.ReadConsoleOutputCharacterW(screen, row, wide, ctypes.c_uint32((y << 16) | (s.left & 0xFFFF)), ctypes.byref(ctypes.c_uint32()))
        rows.append(row.value)
    return re.sub(r"\s", "", "".join(rows))


def main() -> int:
    pid, line = int(sys.argv[1]), sys.stdin.readline().strip()
    system = ctypes.WinDLL("kernel32", use_last_error=True)
    system.FreeConsole()
    if not system.AttachConsole(pid):
        print(f"its window cannot be reached ({ctypes.get_last_error()})", file=sys.stderr)
        return 1
    keys, screen = (ctypes.c_void_p(part(system, name)) for name in ("CONIN$", "CONOUT$"))
    wanted = re.sub(r"\s", "", line)
    before = _shown(system, screen).count(wanted)  # an old conversation may show it already
    _press(system, keys, line)
    for _ in range(20):
        time.sleep(0.1)
        if _shown(system, screen).count(wanted) > before:
            _press(system, keys, "\r")
            return 0
    print("the line did not appear in its window", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
