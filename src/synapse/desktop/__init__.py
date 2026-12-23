"""The desktop app: a window on the background process, like the terminal interface. See docs/desktop.md."""

from __future__ import annotations

import sys
from pathlib import Path


def main(root: Path | None, demo: bool = False) -> int:
    """Open the window and stay until it is closed.

    ``root``: the project to open. None shows the recent projects, or the demo if ``demo`` is set.
    """
    try:
        import webview  # noqa: F401
    except ImportError:
        print('The desktop app needs one more package. Install it with: uv tool install "synapse-orch[desktop]"', file=sys.stderr)
        return 1
    from synapse.desktop.window import show
    from synapse.host import mac

    mac.settle_in()
    return show(root, demo)
