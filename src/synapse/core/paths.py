"""Repository-relative paths in one normal form, so that locks compare correctly."""

from __future__ import annotations

import re
import unicodedata

_DRIVE = re.compile(r"^[A-Za-z]:")


class BadPath(ValueError):
    pass


def normalize(path: str, root: str | None = None) -> str:
    """Return a clean ``a/b/c`` path relative to the repository.

    ``root`` is the agent's own checkout. Each agent may have a different one, so
    absolute paths are made relative before they reach the lock table. The
    repository itself is written as ``.``.
    """
    text = path.strip().replace("\\", "/")
    if not text:
        raise BadPath("empty path")
    absolute = text.startswith("/") or bool(_DRIVE.match(text))
    if absolute:
        if not root:
            raise BadPath(f"{path!r} is absolute and no checkout folder is known")
        base = root.replace("\\", "/").rstrip("/")
        if key(text) != key(base) and not key(text).startswith(key(base) + "/"):
            raise BadPath(f"{path!r} is outside the repository")
        text = "/".join(text.split("/")[base.count("/") + 1 :]).lstrip("/")  # by folders, because an accent can be one letter or two
    parts: list[str] = []
    for part in text.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                raise BadPath(f"{path!r} is outside the repository")
            parts.pop()
        else:
            parts.append(part)
    return "/".join(parts) or "."


def key(path: str) -> str:
    """The comparison key. Case is ignored because one team can mix Windows, macOS and Linux.

    So is how an accent is written: macOS takes both ways for the same file.
    """
    return path.casefold() if path.isascii() else unicodedata.normalize("NFC", unicodedata.normalize("NFC", path).casefold())


def ancestors(path_key: str) -> list[str]:
    """Every folder above ``path_key``, nearest first, ending with the repository root."""
    if path_key == ".":
        return []
    parts = path_key.split("/")
    return ["/".join(parts[:i]) for i in range(len(parts) - 1, 0, -1)] + ["."]
