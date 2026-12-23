"""Brings the terminal window of a program to the front. Windows only.

Which window belongs to a program can only be asked from inside its console, and a
process can belong to one console at a time, so this needs a process of its own.
"""

from __future__ import annotations

import ctypes
import sys
import time

_OWNER, _RESTORE, _ALT, _UP = 3, 9, 0x12, 2


def main() -> int:
    system, user = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.WinDLL("user32", use_last_error=True)
    for ask in (system.GetConsoleWindow, user.GetAncestor, user.GetForegroundWindow):
        ask.restype = ctypes.c_void_p
    system.FreeConsole()
    if not system.AttachConsole(int(sys.argv[1])):
        print(f"its window cannot be reached ({ctypes.get_last_error()})", file=sys.stderr)
        return 1
    # In Windows Terminal, the console only has an invisible window, which belongs to the one that you see
    window = ctypes.c_void_p(user.GetAncestor(ctypes.c_void_p(system.GetConsoleWindow()), _OWNER))
    system.FreeConsole()
    if not window or not user.IsWindowVisible(window):
        print("it has no window of its own", file=sys.stderr)
        return 1
    if user.IsIconic(window):
        user.ShowWindow(window, _RESTORE)
    for _ in range(5):
        user.SetForegroundWindow(window)
        time.sleep(0.05)
        if user.GetForegroundWindow() == window.value:
            return 0
        user.keybd_event(_ALT, 0, 0, 0)  # Windows lets a program come to the front only after a key was pressed
        user.keybd_event(_ALT, 0, _UP, 0)
    return 0  # it is open and its place in the taskbar blinks


if __name__ == "__main__":
    raise SystemExit(main())
