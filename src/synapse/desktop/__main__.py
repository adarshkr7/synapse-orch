"""How Synapse.app starts, see packaging/macos/launcher.c. Everybody else types: synapse desktop"""

import faulthandler
import os
import sys

from synapse.cli import main
from synapse.host import places

if sys.argv[1:] != ["--version"]:
    sys.argv[1:] = ["desktop", *(["demo"] if "demo" in sys.argv[1:] else []), "--stay"]
    if not os.isatty(2):  # started from the Finder, which throws away what a program says
        places.home().mkdir(parents=True, exist_ok=True)
        log = os.open(places.home() / "desktop.log", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.dup2(log, 1)
        os.dup2(log, 2)
        faulthandler.enable()
raise SystemExit(main())
