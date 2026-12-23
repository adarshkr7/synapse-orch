import os
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from helpers import World  # noqa: E402

# No test may ever touch the real Synapse folder. Most set one of their own on top of this.
_home = tempfile.TemporaryDirectory(prefix="synapse-tests-", ignore_cleanup_errors=True)
os.environ["SYNAPSE_HOME"] = _home.name
os.environ["SYNAPSE_HIDDEN"] = "1"  # nor may it open windows on your screen
os.environ["SYNAPSE_QUIET"] = "1"  # or send you notifications


@pytest.fixture
def world(tmp_path):
    w = World(tmp_path / "events.db")
    yield w
    w.check_rules()
    w.crash()  # whatever a test did must survive a restart
    w.k.log.close()
