"""Where Synapse keeps things that must not be inside the project."""

from __future__ import annotations

import hashlib
import os
import re
import secrets
import shutil
import time
import unicodedata
from pathlib import Path

from synapse.host import mac


def home() -> Path:
    return Path(os.environ.get("SYNAPSE_HOME") or Path.home() / ".synapse")


def fold(path: str) -> str:
    """One spelling for everything that the system takes for the same path. macOS ignores case, and how an accent is written."""
    if not mac.MAC:
        return os.path.normcase(path)
    return path.casefold() if path.isascii() else unicodedata.normalize("NFC", unicodedata.normalize("NFC", path).casefold())


def project_root(start: Path | str) -> Path:
    """The folder with the git repository, or ``start`` itself."""
    here = Path(start).resolve()
    if mac.MAC:
        here = Path(mac.true_path(str(here)))
    for folder in (here, *here.parents):
        if (folder / ".git").exists():
            return folder
    return here


def data_folder(root: Path) -> Path:
    """One private folder per project, named so that a person can recognise it."""
    real = str(Path(root).resolve())
    tag = hashlib.sha256(os.path.normcase(real).encode()).hexdigest()[:10]
    name = re.sub(r"[^A-Za-z0-9_-]+", "-", Path(real).name).strip("-") or "project"
    folder = home() / "projects" / f"{name}-{tag}"
    if not folder.exists():
        folder.mkdir(parents=True, exist_ok=True)
        folder.parent.chmod(0o700)  # on macOS and Linux others could read it. Windows has private home folders and ignores this
    return folder


def write_private(path: Path, text: str, bom: bool = False, like: Path | None = None) -> None:
    """Appears complete or not at all. Only this user can read it, unless it replaces a file ``like`` that others may read."""
    new = path.with_name(f"{path.name}.{secrets.token_hex(4)}.tmp")
    try:
        with open(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600), "wb") as f:
            f.write((b"\xef\xbb\xbf" if bom else b"") + text.encode())
        if like:
            shutil.copymode(like, new)
        for _ in range(50):
            try:
                os.replace(new, path)
                return
            except PermissionError:  # Windows: someone is reading the old one at this moment
                time.sleep(0.02)
        raise OSError(f"{path} cannot be written")
    finally:
        new.unlink(missing_ok=True)
