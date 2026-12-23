"""Your ``.env`` files, and what agents get of them. The rules are in ARCHITECTURE.md, section 7.

Your file stays the original and is only changed when you ask for it. Agents get
a file that is written here. No value ever leaves this module except to you, to
the agents' folders, and to the checks that look for it before something is saved.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any

from synapse.core.kernel import Refused
from synapse.core.settings import ENV_FILE
from synapse.host import places, scan
from synapse.host.git import Git

NOTHING, TEST, REAL = "nothing", "test", "real"
HOW = {REAL: "the real value", TEST: "a test value", NOTHING: "nothing"}
MARK = "# Written by Synapse for agents."
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]*")
_TEMPLATE = re.compile(r"(?:^|/)\.env\.(?:example|sample|template|dist)$")
_ENTRY = re.compile(
    r"""^(?P<start>[ \t]*(?:export[ \t]+)?(?P<name>[A-Za-z_][A-Za-z0-9_.-]*)[ \t]*=[ \t]*)"""
    r"""(?P<value>"(?:\\.|[^"\\])*"|'[^']*'|`[^`]*`|[^\n]*?)(?P<rest>[ \t]*(?:(?<=[ \t])\#[^\n]*)?)$""",
    re.M | re.S,
)
_PRIVATE = re.compile(r"PASS|PWD|SECRET|TOKEN|CREDENTIAL|PRIVATE|AUTH|SALT|SIGNATURE", re.I)
_PUBLIC = re.compile(r"^(?:NEXT_PUBLIC|VITE|PUBLIC|EXPO_PUBLIC|REACT_APP|NUXT_PUBLIC)_|PUBLIC_KEY", re.I)


def entries(text: str) -> dict[str, re.Match[str]]:
    """name -> its last assignment, which is the one that counts."""
    return {m["name"]: m for m in _ENTRY.finditer(text)}


def plain(written: str) -> str:
    """A value without the quotation marks that it has in the file."""
    if len(written) > 1 and written[0] == written[-1] and written[0] in "\"'`":
        inner = written[1:-1]
        if written[0] != '"':
            return inner
        return re.sub(r"\\(.)", lambda m: {"n": "\n", "r": "\r", "t": "\t"}.get(m[1], m[1] if m[1] in '"\\$`' else m[0]), inner)
    return written


def quoted(value: str) -> str:
    """Written so that the usual readers of such files all get the same value back."""
    if re.fullmatch(r"[\w./:@%+,=~?&-]*", value):
        return value
    if "'" not in value and "\n" not in value and "\r" not in value:
        return f"'{value}'"
    for char, instead in (("\\", "\\\\"), ('"', '\\"'), ("\n", "\\n"), ("\r", "\\r"), ("$", "\\$")):
        value = value.replace(char, instead)
    return f'"{value}"'


def private(name: str, value: str) -> bool:
    """Is this worth looking for elsewhere? Common words such as "production" are not."""
    if len(value) < 8 or "\n" in value or _PUBLIC.search(name):
        return False
    if scan.in_text(value) or _PRIVATE.search(name):
        return value.lower() not in ("localhost", "disabled", "changeme", "password", "development", "production")
    return "KEY" in name.upper() and len(value) >= 16 and bool(re.search(r"\d", value))


class EnvFiles:
    def __init__(self, root: Path, data: Path, git: Git | None = None) -> None:
        self.root, self.git = root, git
        self.link: list[str] = []  # shared folders: what is in them is shared as it is
        self._path = data / "env.json"  # {file: {name: {"give": ..., "test": ...}}}
        self._written = data / "env-files.json"  # every file that agents were ever given, to take it back when you delete yours
        self._lock = threading.RLock()
        self._found: tuple[float, list[str]] = (-1e9, [])
        self._known: tuple[Any, dict[str, str]] = (None, {})

    # ---- which files there are ------------------------------------------------------------

    def files(self, age: float = 10) -> list[str]:
        """Every .env file in the project that is not in git. ``age``: how many seconds old the answer may be."""
        at, found = self._found
        if time.monotonic() - at > age:
            names = [p.name for p in self.root.glob(".env*") if p.is_file()]
            if self.git:
                # Folders that are ignored as a whole, such as node_modules, are not searched.
                names += self.git.names("ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory")
                names += self.git.names("ls-files", "-z", "--others", "--exclude-standard")
            tracked = set(self.tracked())
            linked = tuple(f"{name}/" for name in self.link)
            found = sorted({n for n in names if ENV_FILE.search(n) and n not in tracked and not n.startswith((".synapse/", *linked))}, key=lambda n: (n.count("/"), n))
            self._found = time.monotonic(), found
        return [n for n in found if (self.root / n).is_file()]

    def tracked(self) -> list[str]:
        return [n for n in self.git.names("ls-files", "-z", "--", ":(glob)**/.env*") if ENV_FILE.search(n)] if self.git else []

    def _read(self, file: str) -> str:
        try:
            return (self.root / file).read_bytes().decode("utf-8-sig", "replace").replace("\r\n", "\n")
        except OSError:
            return ""

    def _choices(self) -> dict[str, dict[str, dict[str, str]]]:
        try:
            return json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def stamp(self) -> Any:
        """Changes whenever a file or a choice does."""
        out = []
        for path in (self._path, *(self.root / n for n in dict.fromkeys([".env", *self._found[1]]))):
            try:
                found = path.stat()
                out.append((str(path), found.st_mtime_ns, found.st_size))
            except OSError:
                pass
        return tuple(out)

    # ---- what you see ------------------------------------------------------------------------

    def overview(self) -> list[dict[str, Any]]:
        """Names and choices, never a value."""
        with self._lock:
            choices, files, tracked = self._choices(), self.files(0), self.tracked()
            out = []
            for file in dict.fromkeys([".env", *files, *choices]):
                if file in tracked:
                    continue  # it is listed below
                have, chosen = entries(self._read(file)), choices.get(file, {})
                if file not in files and file != ".env" and not any(c.get("test") for c in chosen.values()):
                    continue
                names = [*have, *(n for n, c in chosen.items() if n not in have and c.get("test"))]
                variables = [{
                    "name": n, "give": self._given(chosen.get(n, {}), n in have), "set": n in have, "empty": n in have and not plain(have[n]["value"]),
                    "test": bool(chosen.get(n, {}).get("test")),
                } for n in names]  # fmt: skip
                ignored = not self.git or not (self.root / file).exists() or self.git.try_("check-ignore", "-q", file)[0]
                out.append({"file": file, "exists": file in files, "ignored": ignored, "tracked": False, "variables": variables, "missing": self._missing(file, files)})
            out += [{"file": f, "exists": True, "ignored": False, "tracked": True, "variables": [{"name": n, "give": REAL, "set": True, "empty": not plain(m["value"]), "test": False}
                     for n, m in entries(self._read(f)).items()], "missing": []} for f in tracked]  # fmt: skip
            return out

    @staticmethod
    def _given(choice: dict[str, str], there: bool) -> str:
        how = choice.get("give", NOTHING)
        return NOTHING if (how == REAL and not there) or (how == TEST and "test" not in choice) else how

    def _missing(self, file: str, files: list[str]) -> list[str]:
        """What the example next to it names, and no .env file there sets."""
        folder, _, name = file.rpartition("/")
        if name != ".env":
            return []
        place = self.root / folder
        wanted = [n for p in sorted(place.glob(".env.*")) if _TEMPLATE.search(p.name) for n in entries(self._read(str(p.relative_to(self.root))))]
        there = {n for f in {*files, file} if f.rpartition("/")[0] == folder for n in entries(self._read(f))}
        return [n for n in dict.fromkeys(wanted) if n not in there]

    def value(self, file: str, name: str, which: str) -> str:
        """For your own eyes, when you ask to see one."""
        self._mine(file)
        if which == TEST:
            return self._choices().get(file, {}).get(name, {}).get("test", "")
        found = entries(self._read(file)).get(name)
        return plain(found["value"]) if found else ""

    def find(self, name: str) -> str:
        """The file that has this variable. You may write ``backend/.env:NAME`` if several do."""
        file, _, name = name.rpartition(":")
        found = [f["file"] for f in self.overview() if not f["tracked"] and (not file or f["file"] == file) and any(v["name"] == name for v in f["variables"])]
        if len(found) > 1:
            raise Refused(f"{name} is in several files. Write one of: {', '.join(f'{f}:{name}' for f in found)}")
        if not found:
            raise Refused(f"There is no variable {name}{f' in {file}' if file else ''}. See /env.")
        return found[0]

    # ---- what you change ----------------------------------------------------------------------

    def _mine(self, file: str) -> None:
        if file in self.tracked():
            raise Refused(f"{file} is in git, so everyone who has this project can read it, and so can the agents. Take it out of git first: git rm --cached {file}")
        if file != ".env" and file not in self.files() and file not in self._choices():
            raise Refused(f"{file} is not one of this project's .env files.")

    def give(self, file: str, name: str, how: str, test: str | None = None) -> None:
        """What agents get of one variable."""
        with self._lock:
            self._mine(file)
            self._named(name)
            if how not in HOW:
                raise Refused(f"Agents can get {', '.join(HOW)}.")
            choices = self._choices()
            choice = choices.setdefault(file, {}).setdefault(name, {})
            if test is not None:
                choice["test"] = test
            if how == TEST and "test" not in choice:
                raise Refused(f"{name} has no test value yet. Enter one in the desktop app: synapse desktop")
            if how == REAL and name not in entries(self._read(file)):
                raise Refused(f"{name} has no value in {file} yet.")
            choice["give"] = how
            self._save(choices)

    def _save(self, choices: dict[str, Any]) -> None:
        places.write_private(self._path, json.dumps(choices, ensure_ascii=False, indent=1))

    @staticmethod
    def _named(name: str) -> None:
        if not _NAME.fullmatch(name):
            raise Refused("A name has letters, digits and _ only, and does not start with a digit.")

    def set(self, file: str, name: str, value: str) -> str:
        """Change your own file. Everything else in it stays exactly as it is. Returns what you should know."""
        with self._lock:
            self._mine(file)
            self._named(name)
            if "\0" in value:
                raise Refused("A value cannot contain that character.")
            text = self._read(file)
            if found := entries(text).get(name):
                text = text[: found.start("value")] + quoted(value) + text[found.end("value") :]
            else:
                text += ("\n" if text and not text.endswith("\n") else "") + f"{name}={quoted(value)}\n"
            return self._write(file, text)

    def remove(self, file: str, name: str) -> None:
        with self._lock:
            self._mine(file)
            text, choices = self._read(file), self._choices()
            if name in entries(text):
                for found in reversed([m for m in _ENTRY.finditer(text) if m["name"] == name]):
                    text = text[: found.start()] + text[found.end() + 1 :]
                self._write(file, text)
            if choices.get(file, {}).pop(name, None) is not None:
                self._save(choices)

    def _write(self, file: str, text: str) -> str:
        path = Path(os.path.realpath(self.root / file))  # a link stays a link
        try:
            old = path.read_bytes()
        except FileNotFoundError:
            old = b""
        body = text.replace("\n", "\r\n") if b"\r\n" in old else text
        places.write_private(path, body, bom=old.startswith(b"\xef\xbb\xbf"), like=path if old else None)
        self._found = -1e9, []
        if self.git and not self.git.try_("check-ignore", "-q", file)[0]:
            exclude = Path(self.git("rev-parse", "--path-format=absolute", "--git-path", "info/exclude"))
            before = exclude.read_text(encoding="utf-8", errors="replace") if exclude.exists() else ""
            exclude.parent.mkdir(parents=True, exist_ok=True)
            exclude.write_text(before.rstrip("\n") + ("\n" if before.strip() else "") + f"/{file}\n", encoding="utf-8", newline="\n")
            return f"git did not ignore {file}, so it could have been committed by accident. It is ignored on this computer now. Add it to .gitignore for everyone else."
        return ""

    # ---- what agents get -----------------------------------------------------------------------

    def for_agents(self) -> dict[str, str]:
        """file -> the text that belongs into every agent's folder."""
        with self._lock:
            tracked = self.tracked()  # agents have those anyway, and an edit to one is an edit to the project
            choices, out = {f: c for f, c in self._choices().items() if f not in tracked}, {}
            for file in dict.fromkeys([*self.files(), *(f for f, c in choices.items() if any(self._given(x, False) == TEST for x in c.values()))]):
                have, chosen = entries(self._read(file)), choices.get(file, {})
                given = {n: self._given(chosen.get(n, {}), n in have) for n in dict.fromkeys([*have, *chosen])}
                held = [n for n in have if given[n] == NOTHING]
                lines = [f"{MARK} The user decides what is in here."]
                if held:
                    lines.append(f"# Held back: {', '.join(held)}. If you cannot work without one, ask for it by name with the variable tool.")
                lines += [f"{n}={have[n]['value'] if how == REAL else quoted(chosen[n]['test'])}" for n, how in given.items() if how != NOTHING]
                out[file] = "\n".join(lines) + "\n"
            return out

    def share(self, folder: Path) -> None:
        """Bring the .env files in one workspace up to date."""
        inside, wanted = os.path.realpath(folder), self.for_agents()
        try:
            ever = json.loads(self._written.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            ever = []
        if set(wanted) - set(ever):
            places.write_private(self._written, json.dumps(sorted({*ever, *wanted})))
        for file, text in wanted.items():
            target = folder / file
            if not os.path.realpath(target).startswith(inside + os.sep):  # through a link it would be your own file
                continue
            if target.is_dir():
                shutil.rmtree(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.exists() or target.read_bytes() != text.encode():
                places.write_private(target, text)
        for file in set(ever) - set(wanted):  # you deleted it
            target = folder / file
            if target.is_file() and os.path.realpath(target).startswith(inside + os.sep) and target.read_bytes().startswith(MARK.encode()):
                target.unlink()

    def gives(self, name: str) -> str:
        """The file in which agents find this variable now, or an empty string."""
        with self._lock:
            tracked = self.tracked()
            choices = {f: c for f, c in self._choices().items() if f not in tracked}
            for file in dict.fromkeys([*self.files(), *choices]):
                if self._given(choices.get(file, {}).get(name, {}), name in entries(self._read(file))) != NOTHING:
                    return file
            return next((f for f in tracked if name in entries(self._read(f))), "")

    # ---- keeping values out of everything else ------------------------------------------------------

    def secrets(self) -> dict[str, str]:
        """Real values that must not turn up anywhere else -> the name of their variable."""
        now = self.stamp()
        if self._known[0] != now:
            found = {}
            for file in dict.fromkeys([".env", *self._found[1]]):
                for name, m in entries(self._read(file)).items():
                    if private(name, value := plain(m["value"])):
                        found[value] = name
            self._known = now, found
        return self._known[1]

    def redact(self, text: str) -> str:
        for value, name in sorted(self.secrets().items(), key=lambda x: -len(x[0])):
            text = text.replace(value, f"[the value of {name}]")
        return text
