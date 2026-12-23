"""The system's window around the page: icon, title bar, folder picker, and nowhere else to go."""

from __future__ import annotations

import logging
import os
import queue
import shutil
import sys
import threading
import time
from collections.abc import Callable
from importlib.resources import as_file, files
from pathlib import Path
from typing import Any

import webview

from synapse.desktop.app import App, Preferences
from synapse.desktop.server import Server
from synapse.host.mac import MAC, bundle

SMALLEST = (900, 600)
# The same as --ground and --ink in app.css, for the title bar and the moment before the page is drawn.
COLOURS = {
    "graphite": {"light": ("#f8f8f7", "#1a1b1c"), "dark": ("#18191a", "#eeefee")},
    "petrol": {"light": ("#f0f5f4", "#0f2c2f"), "dark": ("#0e2023", "#e7f1ef")},
    "midnight": {"light": ("#f3f5f9", "#15213a"), "dark": ("#111826", "#e9eef7")},
}


def system_theme() -> str:
    """What the system asks for, for the title bar and the first moment."""
    if MAC:
        from synapse.desktop import mac

        return mac.system_theme()
    try:
        if os.name == "nt":
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
                return "light" if winreg.QueryValueEx(key, "AppsUseLightTheme")[0] else "dark"
    except OSError:
        pass
    return "light"


class Window:
    """What the app may ask of the window. Nothing here waits, because the window may be busy or not there yet."""

    def __init__(self, preferences: Preferences, icon: Path) -> None:
        self.preferences, self.icon = preferences, icon
        self.view: Any = None
        self.home = ""
        self.leftover = ""  # the browser's temporary folder
        self._todo: queue.Queue[Callable[[], object]] = queue.Queue()

    def open(self, home: str) -> None:
        webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = False  # it would open any kind of address; see App.open_pull_request
        webview.settings["ALLOW_FILE_URLS"] = False
        webview.settings["ALLOW_DOWNLOADS"] = False
        self.home = home
        p = self.preferences
        self.view = webview.create_window(
            "Synapse", home, width=p.size[0], height=p.size[1], maximized=p.maximised and not MAC, min_size=SMALLEST, background_color=COLOURS[p.tone][self._look()][0],
            text_select=True, zoomable=True, easy_drag=False,
        )  # fmt: skip
        events = self.view.events
        events.before_show += self._prepare
        events.shown += lambda: threading.Thread(target=self._work, daemon=True).start()  # pywebview's own thread would keep the program from ending
        events.loaded += self._stay
        events.resized += self._resized
        if not MAC:  # there it means full screen, in which no app opens
            events.maximized += lambda: setattr(p, "maximised", True)
            events.restored += lambda: setattr(p, "maximised", False)
        events.closing += self._closing
        if MAC:
            from synapse.desktop import mac

            events.closed += mac.wake

    def _look(self) -> str:
        return system_theme() if self.preferences.theme == "system" else self.preferences.theme

    def _work(self) -> None:
        while True:
            try:
                self._todo.get()()
            except Exception:  # the window is closing
                return

    # ---- asked by the app -----------------------------------------------------------

    def choose_folder(self) -> str | None:
        found = self.view.create_file_dialog(webview.FileDialog.FOLDER)
        return found[0] if found else None

    def title(self, text: str) -> None:
        self._todo.put(lambda: self.view.set_title(text))

    def theme(self, name: str) -> None:
        self._todo.put(self._paint)

    def close(self) -> None:
        threading.Thread(target=self.view.destroy, daemon=True).start()

    # ---- the window itself -------------------------------------------------------------

    def _resized(self, width: int, height: int) -> None:
        if not MAC and not self.preferences.maximised and width >= SMALLEST[0] and height >= SMALLEST[1]:
            self.preferences.size = [width, height]

    def _closing(self) -> None:
        if MAC:
            from synapse.desktop import mac

            self.preferences.size = mac.tell(lambda: mac.size(self.view.native)) or self.preferences.size
        self.preferences.save()

    def _stay(self) -> None:
        """For systems where leaving cannot be prevented: come straight back. A page from elsewhere finds nothing to call here."""
        address = self.view.get_current_url()
        if address and not address.startswith(self.home):
            self.view.load_url(self.home)

    def _prepare(self) -> None:
        if MAC:
            from synapse.desktop import mac

            self._kept = mac.tell(lambda: mac.prepare(self.view, self.home))
            self._paint()
        if os.name != "nt":
            return
        try:
            from System.Drawing import Icon

            form = self.view.native
            form.Icon = Icon(str(self.icon))  # it has a simpler drawing for small sizes
            form.browser.webview.NavigationStarting += self._leaving
            self.leftover = str(form.browser.user_data_folder)
        except Exception as problem:  # another version of pywebview: _stay still holds
            print(f"Synapse: {problem}", file=sys.stderr)
        self._paint()

    def _leaving(self, _: Any, going: Any) -> None:
        if not str(going.Uri).startswith(self.home):
            going.Cancel = True

    def _paint(self) -> None:
        """The title bar gets the colour of the page. Windows 10 and macOS only know dark and light."""
        if MAC:
            from synapse.desktop import mac

            mac.tell(lambda: mac.paint(self.view.native, self.preferences.theme))
        if os.name != "nt":
            return
        import ctypes

        look = self._look()
        ground, ink = COLOURS[self.preferences.tone][look]
        window = ctypes.c_void_p(self.view.native.Handle.ToInt64())
        for what, value in ((20, look == "dark"), (35, _colour(ground)), (36, _colour(ink))):
            ctypes.windll.dwmapi.DwmSetWindowAttribute(window, what, ctypes.byref(ctypes.c_int(value)), 4)


def _tidy(folder: str) -> None:
    """The browser lets go of its files a moment after its window is gone."""
    for _ in range(20):
        if not folder or not os.path.exists(folder):
            return
        shutil.rmtree(folder, ignore_errors=True)
        time.sleep(0.1)


def _colour(text: str) -> int:
    red, green, blue = bytes.fromhex(text[1:])
    return red | green << 8 | blue << 16


def show(root: Path | None, demo: bool) -> int:
    if os.name == "nt":
        import ctypes

        from synapse.desktop.start_menu import IDENTITY

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(IDENTITY)  # its own place and icon in the taskbar
    if MAC:
        from synapse.desktop import mac

        if not mac.may_start():
            return 1
    logging.getLogger("pywebview").setLevel(logging.ERROR)  # it warns about the folder that _tidy removes
    preferences = Preferences()
    with as_file(files("synapse.desktop").joinpath("page", "logo.ico" if os.name == "nt" else "logo.png")) as icon:
        window = Window(preferences, icon)
        app = App(window, preferences)
        server = Server(app)
        window.open(server.home)
        server.begin()
        app.begin(root, demo)
        try:
            webview.start(icon=None if os.name == "nt" or bundle() else str(icon))
        except webview.WebViewException as problem:
            print(f"The window could not be opened: {problem}", file=sys.stderr)
            return 1
        finally:
            server.shutdown()
            app.end()
            _tidy(window.leftover)
    return 0
