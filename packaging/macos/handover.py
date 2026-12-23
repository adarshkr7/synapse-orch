"""Makes the zip for a person who tries Synapse on their Mac:  python packaging/macos/handover.py [folder for the zip]

Runs anywhere. It takes only what the test needs, and refuses if anything says who or where you are.
"""

from __future__ import annotations

import getpass
import hashlib
import platform
import re
import subprocess
import sys
import time
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
TOP = "Synapse-Mac-Test"
PARTS = ("README.md", "ARCHITECTURE.md", "commands.md", "pyproject.toml", "uv.lock", "src", "tests", "docs", "packaging")
KINDS = {".py", ".md", ".toml", ".lock", ".js", ".mjs", ".css", ".html", ".tcss", ".svg", ".png", ".ico", ".woff2", ".c", ".sh", ".plist", ".json", ".txt"}
ADDRESS = re.compile(rb"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
MADE_UP = (b".invalid", b".example", b"@example.com", b"@github.com")  # git@github.com is nobody's


def files() -> list[Path]:
    found = [ROOT / p for p in PARTS if (ROOT / p).is_file()]
    for part in PARTS:
        found += [p for p in (ROOT / part).rglob("*") if p.is_file() and not any(x.startswith(".") or x == "__pycache__" for x in p.relative_to(ROOT).parts)]
    if strange := sorted({p for p in found if p.suffix not in KINDS}):
        raise SystemExit("These files are of a kind that the test does not need. Remove them, or add the kind to KINDS:\n" + "\n".join(map(str, strange)))
    return sorted(set(found))


def yours() -> set[bytes]:
    """Words that would say who you are. Taken from this computer, so that they are not written here."""
    words = {getpass.getuser(), Path.home().name, platform.node(), str(ROOT), ROOT.as_posix(), str(Path.home()), Path.home().as_posix()}
    for what in ("user.name", "user.email"):
        try:
            words.add(subprocess.run(["git", "config", "--global", what], capture_output=True, text=True, encoding="utf-8").stdout.strip())
        except OSError:
            pass
    return {w.lower().encode() for w in words if len(w) > 2}


def private(name: str, content: bytes, words: set[bytes]) -> list[str]:
    small = content.lower() + b"\n" + name.lower().encode()
    found = [f"{name}: contains a name or a folder of yours" for w in words if re.search(rb"(?<![a-z0-9])" + re.escape(w) + rb"(?![a-z0-9])", small)]
    return found + [f"{name}: contains the address {a.decode()}" for a in ADDRESS.findall(content) if not a.endswith(MADE_UP)]


def main(target: Path) -> None:
    pack = {f"project/{p.relative_to(ROOT).as_posix()}": p.read_bytes() for p in files()}
    for name in ("START-HERE.html", "check.sh"):
        pack[name] = pack[f"project/packaging/macos/handover/{name}"].replace(b"\r\n", b"\n")
    content = hashlib.sha256(b"".join(n.encode() + b"\0" + c for n, c in sorted(pack.items()))).hexdigest()[:10]
    pack["version.txt"] = f"{time.strftime('%Y-%m-%d')} {content}\n".encode()
    words = yours()
    if problems := [x for n, c in pack.items() for x in private(n, c, words)]:
        raise SystemExit("Nothing was made, because of this:\n" + "\n".join(sorted(set(problems))))
    target.mkdir(parents=True, exist_ok=True)
    out = target / f"{TOP}.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zipped:
        for name, data in sorted(pack.items()):
            entry = zipfile.ZipInfo(f"{TOP}/{name}", time.localtime()[:6])
            entry.create_system, entry.compress_type = 3, zipfile.ZIP_DEFLATED  # 3: with the rights of a Unix file
            entry.external_attr = (0o100755 if name.endswith(".sh") else 0o100644) << 16
            zipped.writestr(entry, data)
    print(f"{out}\n{len(pack)} files, {out.stat().st_size // 1024} KB, version {pack['version.txt'].decode().strip()}")


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "dist")
