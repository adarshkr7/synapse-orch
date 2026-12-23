"""Puts Synapse into the Start menu of Windows, from where it can be pinned to the taskbar.

An installed Python package has commands, but no entry there. The entry carries the same name as the
window (``IDENTITY``). Without it Windows would show the window as a second icon next to the pinned one.
"""

from __future__ import annotations

import ctypes
import sys
import uuid
from importlib.resources import files
from pathlib import Path
from typing import Any

from synapse.host import places

IDENTITY = "Synapse.Desktop"
_LINK, _I_LINK = "00021401-0000-0000-C000-000000000046", "000214F9-0000-0000-C000-000000000046"
_I_FILE, _I_STORE = "0000010b-0000-0000-C000-000000000046", "886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"
_IDENTITY_KEY = "9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"
_RELEASE = 2  # the position of a function in the tables of shobjidl_core.h, objidl.h and propsys.h
_DESCRIPTION, _FOLDER, _ARGUMENTS, _ICON, _PROGRAM = 7, 9, 11, 17, 20
_LOAD, _SAVE = 5, 6
_GET, _SET, _COMMIT = 5, 6, 7


class _Key(ctypes.Structure):
    _fields_ = (("group", ctypes.c_byte * 16), ("number", ctypes.c_uint32))


class _Value(ctypes.Structure):  # PROPVARIANT, as far as it is needed for a text
    _fields_ = (("kind", ctypes.c_uint16), ("_", ctypes.c_uint16 * 3), ("text", ctypes.c_void_p), ("__", ctypes.c_void_p))


def _guid(text: str) -> Any:
    return (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(text).bytes_le)


def _call(thing: ctypes.c_void_p, position: int, *arguments: Any) -> None:
    table = ctypes.cast(thing, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    kind = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, *(type(a) for a in arguments))  # type: ignore[attr-defined]
    kind(table[position])(thing, *arguments)  # raises OSError if Windows says no


class _Link:
    """One shortcut file, through the interfaces that Windows has for it."""

    def __init__(self) -> None:
        self.parts: list[ctypes.c_void_p] = []
        ole = ctypes.OleDLL("ole32")  # type: ignore[attr-defined]
        try:
            ole.CoInitialize(None)
        except OSError:  # this thread already uses it in another way, which is fine too
            self.leave = lambda: None
        else:
            self.leave = ctypes.windll.ole32.CoUninitialize  # type: ignore[attr-defined]
        self.link = self._keep(ctypes.c_void_p())
        ole.CoCreateInstance(_guid(_LINK), None, 1, _guid(_I_LINK), ctypes.byref(self.link))
        self.file, self.store = self._as(_I_FILE), self._as(_I_STORE)

    def _keep(self, thing: ctypes.c_void_p) -> ctypes.c_void_p:
        self.parts.append(thing)
        return thing

    def _as(self, interface: str) -> ctypes.c_void_p:
        found = self._keep(ctypes.c_void_p())
        _call(self.link, 0, ctypes.cast(_guid(interface), ctypes.c_void_p), ctypes.cast(ctypes.pointer(found), ctypes.c_void_p))
        return found

    def __enter__(self) -> _Link:
        return self

    def __exit__(self, *_: object) -> None:
        for part in reversed(self.parts):
            if part:
                table = ctypes.cast(part, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
                ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(table[_RELEASE])(part)  # type: ignore[attr-defined]
        self.leave()

    def text(self, position: int, text: str) -> None:
        _call(self.link, position, ctypes.c_wchar_p(text))

    def identity(self, new: str = "") -> str:
        key = _Key(_guid(_IDENTITY_KEY), 5)
        where = ctypes.cast(ctypes.pointer(key), ctypes.c_void_p)
        if new:
            kept = ctypes.create_unicode_buffer(new)  # Windows copies it
            value = _Value(kind=31, text=ctypes.addressof(kept))
            _call(self.store, _SET, where, ctypes.cast(ctypes.pointer(value), ctypes.c_void_p))
            _call(self.store, _COMMIT)
            return new
        value = _Value()
        _call(self.store, _GET, where, ctypes.cast(ctypes.pointer(value), ctypes.c_void_p))
        found = ctypes.wstring_at(value.text) if value.kind == 31 and value.text else ""
        ctypes.windll.ole32.PropVariantClear(ctypes.byref(value))  # type: ignore[attr-defined]
        return found


def programs() -> Path:
    """Your own part of the Start menu, also if you moved it."""
    found = ctypes.create_unicode_buffer(260)
    ctypes.OleDLL("shell32").SHGetFolderPathW(None, 2, None, 0, found)  # type: ignore[attr-defined]
    return Path(found.value)


def identity(path: Path) -> str:
    with _Link() as link:
        _call(link.file, _LOAD, ctypes.c_wchar_p(str(path)), ctypes.c_uint32(0))
        return link.identity()


def add(folder: Path | None = None) -> Path:
    """Make the entry, or bring it up to date. Refuses to replace the entry of another program called Synapse."""
    path = (folder or programs()) / "Synapse.lnk"
    if path.exists() and identity(path) != IDENTITY:
        raise FileExistsError(f"The Start menu already has an entry named Synapse that belongs to another program: {path}")
    home = places.home()
    home.mkdir(parents=True, exist_ok=True)
    with _Link() as link:
        link.text(_PROGRAM, str(Path(sys.executable).with_name("pythonw.exe")))  # the one without a console window
        link.text(_ARGUMENTS, "-m synapse desktop")
        link.text(_FOLDER, str(home))  # not a project, so the app shows the recent ones
        link.text(_DESCRIPTION, "One terminal, many coding agents, one project")
        _call(link.link, _ICON, ctypes.c_wchar_p(str(files("synapse.desktop").joinpath("page", "logo.ico"))), ctypes.c_int(0))
        link.identity(IDENTITY)
        _call(link.file, _SAVE, ctypes.c_wchar_p(str(path)), ctypes.c_int(1))
    return path
