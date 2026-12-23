"""What the window needs on macOS: the menu bar, dark and light, and nowhere else to go. Imported only there.

It builds on pywebview's own window, so every change of that package needs a look on a Mac. If
something here fails, the app says so and goes on without it, except for the start in a wrong place.
"""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import AppKit
import objc
import WebKit
from PyObjCTools import AppHelper
from webview.platforms.cocoa import BrowserView

from synapse.host import mac, processes

COMMAND, SHIFT, OPTION, CONTROL = AppKit.NSEventModifierFlagCommand, AppKit.NSEventModifierFlagShift, AppKit.NSEventModifierFlagOption, AppKit.NSEventModifierFlagControl
LOOKS = {"light": AppKit.NSAppearanceNameAqua, "dark": AppKit.NSAppearanceNameDarkAqua}


# ---- before the window -----------------------------------------------------------------------


def may_start() -> bool:
    """False if the app is in a place where it cannot stay. Also offers to install git if it is missing."""
    if not mac.bundle():
        AppKit.NSBundle.mainBundle().infoDictionary()["CFBundleName"] = "Synapse"  # otherwise the menu says "Python"
    if why := mac.cannot_stay():
        _ask("Synapse cannot run from here", why, "OK")
        return False
    if (lacking := mac.missing_tools()) and _ask("Synapse needs git for your projects", lacking[0], "Not now", "Install…"):
        subprocess.Popen(["xcode-select", "--install"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True


def _ask(title: str, text: str, *buttons: str) -> int:
    """Which button was pressed. The first one is the default."""
    app = AppKit.NSApplication.sharedApplication()
    app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyRegular)
    app.activateIgnoringOtherApps_(True)
    alert = AppKit.NSAlert.alloc().init()
    alert.setMessageText_(title)
    alert.setInformativeText_(text)
    for name in buttons:
        alert.addButtonWithTitle_(name)
    return int(alert.runModal() - AppKit.NSAlertFirstButtonReturn)


def system_theme() -> str:
    return "dark" if AppKit.NSUserDefaults.standardUserDefaults().stringForKey_("AppleInterfaceStyle") == "Dark" else "light"


# ---- the window ------------------------------------------------------------------------------------


class SynapseNavigation(BrowserView.BrowserDelegate):
    """pywebview's own, but it refuses every address that is not the app's."""

    home = ""

    def webView_decidePolicyForNavigationAction_decisionHandler_(self, view, action, handler):
        address = action.request().URL()
        if self.home and address and str(address.absoluteString()).startswith(self.home):
            objc.super(SynapseNavigation, self).webView_decidePolicyForNavigationAction_decisionHandler_(view, action, handler)
        else:
            handler(WebKit.WKNavigationActionPolicyCancel)

    def webViewWebContentProcessDidTerminate_(self, view):
        view.reload()  # macOS ended the page, for example because memory was short. It gets everything anew


class SynapseActions(AppKit.NSObject):
    """What the entries of the menu bar do, where macOS does not know it by itself."""

    web: Any = None

    def newWindow_(self, _sender):
        app = mac.bundle()
        command = ["open", "-n", str(app)] if app else [sys.executable, "-m", "synapse", "desktop", "--stay"]
        with open("/dev/null", "wb") as nowhere:
            processes.detached(command, nowhere, Path.home())

    def showSettings_(self, _sender):
        self.press("Settings")

    def showHelp_(self, _sender):
        self.press("Help")

    def zoomIn_(self, _sender):
        self.web.setPageZoom_(min(2.0, self.web.pageZoom() + 0.1))

    def zoomOut_(self, _sender):
        self.web.setPageZoom_(max(0.5, self.web.pageZoom() - 0.1))

    def zoomNormal_(self, _sender):
        self.web.setPageZoom_(1.0)

    @objc.python_method
    def press(self, label: str) -> None:
        """Not through pywebview: it would wait here, on the thread that has to give the answer."""
        self.web.evaluateJavaScript_completionHandler_(press(label), None)


def press(label: str) -> str:
    """Presses a button at the top of the page, if a project is open and nothing is in front of it."""
    return f"""if (!document.querySelector("#project").hidden && !document.querySelector("dialog[open]")) document.querySelector('#tools [aria-label="{label}"]')?.click();0"""


def prepare(view: Any, home: str) -> list[Any]:
    """Called on the main thread, before the first address is loaded. Keep what it returns: macOS does not."""
    inner = BrowserView.instances[view.uid]
    stay, actions = SynapseNavigation.alloc().init(), SynapseActions.alloc().init()
    stay.home = home
    inner.webview.setNavigationDelegate_(stay)
    actions.web = inner.webview
    inner.webview.configuration().preferences().setTabFocusesLinks_(True)  # otherwise Tab leaves out the buttons
    AppHelper.callAfter(_menu_bar, actions)  # pywebview makes one of its own first
    return [stay, actions]


def paint(window: Any, theme: str) -> None:
    """The title bar, and what the page learns about dark and light. "system" lets both follow the system. From any thread."""
    look = LOOKS.get(theme)
    AppHelper.callAfter(window.setAppearance_, AppKit.NSAppearance.appearanceNamed_(look) if look else None)


def wake() -> None:
    """After the last window has closed. macOS ends an app that was told to stop only when the next event arrives,
    so without this one Synapse would stay in the Dock until somebody moves the mouse. From any thread."""

    def nothing() -> None:
        kind = AppKit.NSEventTypeApplicationDefined
        event = AppKit.NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(kind, (0, 0), 0, 0, 0, None, 0, 0, 0)
        AppKit.NSApplication.sharedApplication().postEvent_atStart_(event, True)

    AppHelper.callAfter(nothing)


def size(window: Any) -> list[int] | None:
    """What to open with next time. None in full screen, which is no size of its own."""
    if window.styleMask() & AppKit.NSWindowStyleMaskFullScreen:
        return None
    frame = window.frame()
    return [int(frame.size.width), int(frame.size.height)]


# ---- the menu bar -------------------------------------------------------------------------------------

LINE = ("", "", "")
MENUS: list[tuple[str, list[tuple[Any, ...]]]] = [  # (title, action, key, further keys). A capital letter includes Shift
    ("Synapse", [
        ("About Synapse", "orderFrontStandardAboutPanel:", ""), LINE,
        ("Settings…", "showSettings:", ","), LINE,
        ("Services", "services", ""), LINE,
        ("Hide Synapse", "hide:", "h"), ("Hide Others", "hideOtherApplications:", "h", OPTION), ("Show All", "unhideAllApplications:", ""), LINE,
        ("Quit Synapse", "terminate:", "q"),
    ]),
    ("File", [("New Window", "newWindow:", "n"), LINE, ("Close Window", "performClose:", "w")]),
    ("Edit", [
        ("Undo", "undo:", "z"), ("Redo", "redo:", "Z"), LINE,
        ("Cut", "cut:", "x"), ("Copy", "copy:", "c"), ("Paste", "paste:", "v"), ("Delete", "delete:", ""), ("Select All", "selectAll:", "a"),
    ]),
    ("View", [
        ("Actual Size", "zoomNormal:", "0"), ("Zoom In", "zoomIn:", "+"), ("Zoom Out", "zoomOut:", "-"), LINE,
        ("Enter Full Screen", "toggleFullScreen:", "f", CONTROL),
    ]),
    ("Window", [("Minimize", "performMiniaturize:", "m"), ("Zoom", "performZoom:", ""), LINE, ("Bring All to Front", "arrangeInFront:", "")]),
    ("Help", [("Synapse Help", "showHelp:", "?")]),
]  # fmt: skip


def _menu_bar(actions: Any) -> None:
    app, bar = AppKit.NSApplication.sharedApplication(), AppKit.NSMenu.alloc().init()
    found: dict[str, Any] = {}
    for title, entries in MENUS:
        found[title] = menu = AppKit.NSMenu.alloc().initWithTitle_(title)
        for name, action, key, *more in entries:
            menu.addItem_(_entry(actions, app, name, action, key, *more))
        holder = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, None, "")
        holder.setSubmenu_(menu)
        bar.addItem_(holder)
    app.setMainMenu_(bar)
    app.setWindowsMenu_(found["Window"])
    app.setHelpMenu_(found["Help"])


def _entry(actions: Any, app: Any, name: str, action: str, key: str, more: int = 0) -> Any:
    if not name:
        return AppKit.NSMenuItem.separatorItem()
    entry = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(name, None if action == "services" else action, key)
    if action == "services":
        services = AppKit.NSMenu.alloc().initWithTitle_(name)
        entry.setSubmenu_(services)
        app.setServicesMenu_(services)
    elif action in OURS:
        entry.setTarget_(actions)
    if key:
        entry.setKeyEquivalentModifierMask_(COMMAND | more)
    return entry


OURS = {"newWindow:", "showSettings:", "showHelp:", "zoomNormal:", "zoomIn:", "zoomOut:"}


def tell(work: Callable[[], Any]) -> Any:
    """Do it, and if this macOS or this pywebview is different, say so instead of ending."""
    try:
        return work()
    except Exception as problem:
        print(f"Synapse: {type(problem).__name__}: {problem}", file=sys.stderr)
        return None
