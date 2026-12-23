"""Git, as far as Synapse needs it. Merges happen on commits and touch no files, so they can be tried freely."""

from __future__ import annotations

import functools
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from synapse.host import mac

NEEDED = (2, 38)  # merge-tree, which merges without touching files
_WITH_BASE = (2, 40)  # the first in which it takes a base. Many Macs still have Apple's 2.39
QUIET: dict[str, Any] = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
_FIXED = [
    "core.longpaths=true", "core.quotepath=false", "commit.gpgsign=false", "gc.auto=0", "maintenance.auto=false", "advice.detachedHead=false",
]  # fmt: skip


class GitError(Exception):
    pass


class _Lookup:
    """One git process that answers "which commit is this?" in under a millisecond.

    Starting git takes 30 to 60 ms on Windows, and this is asked all the time.
    It ends itself after a few quiet seconds, so that it never holds on to files
    that you want to clean up or move.
    """

    QUIET_FOR = 3.0

    def __init__(self, root: Path) -> None:
        self.root = root
        self._lock = threading.Lock()
        self._process: subprocess.Popen[bytes] | None = None
        self._used = 0.0

    def ask(self, name: str) -> str:
        """The full hash, or an empty string if there is no such thing."""
        if "\n" in name:
            return ""
        with self._lock:
            for _ in range(2):
                process = self._process or self._begin()
                self._used = time.monotonic()
                try:
                    assert process.stdin and process.stdout
                    process.stdin.write(name.encode() + b"\n")
                    process.stdin.flush()
                    if line := process.stdout.readline():
                        found = line.decode("utf-8", "replace").strip()
                        return found if re.fullmatch(r"[0-9a-f]{40,64}", found) else ""
                except OSError:
                    pass
                self._end()  # someone ended it; once more with a new one
        raise GitError(f"git does not answer in {self.root}")

    def _begin(self) -> subprocess.Popen[bytes]:
        command = ["git", "cat-file", "--batch-check=%(objectname)"]
        self._process = process = subprocess.Popen(command, cwd=self.root, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **QUIET)
        threading.Thread(target=self._rest, args=(process,), daemon=True).start()
        return process

    def _rest(self, process: subprocess.Popen[bytes]) -> None:
        while True:
            time.sleep(1)
            with self._lock:
                if self._process is not process:
                    return
                if time.monotonic() - self._used > self.QUIET_FOR:
                    self._end()
                    return

    def _end(self) -> None:
        process, self._process = self._process, None
        if process:
            process.kill()
            process.wait()
            for pipe in (process.stdin, process.stdout):
                try:
                    pipe.close() if pipe else None
                except OSError:
                    pass

    def close(self) -> None:
        with self._lock:
            self._end()


class Git:
    def __init__(self, root: Path) -> None:
        self.root = root
        self._lookup = _Lookup(root)
        self._contained: set[tuple[str, str]] = set()  # history never changes, so a yes stays a yes
        self._start = ["git", *(x for pair in _FIXED for x in ("-c", pair))]
        for name, fallback in (("user.name", "Synapse"), ("user.email", "synapse@localhost")):
            if not self.try_("config", name)[1].strip():
                self._start += ["-c", f"{name}={fallback}"]

    def try_(self, *args: object, cwd: Path | None = None, text: str | None = None, env: dict[str, str] | None = None, timeout: float = 600) -> tuple[bool, str, str]:
        """Run git and return (worked, output, errors)."""
        done = subprocess.run(  # bytes, because Python would change the line ends of the input on Windows
            [*getattr(self, "_start", ["git"]), *map(str, args)], cwd=cwd or self.root, capture_output=True, timeout=timeout,
            input=None if text is None else text.encode(), env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C", **(env or {})}, **QUIET,
        )  # fmt: skip
        out, err = (x.decode("utf-8", "replace").replace("\r\n", "\n") for x in (done.stdout, done.stderr))
        return done.returncode == 0, out, err

    def __call__(self, *args: object, **options: Any) -> str:
        ok, out, err = self.try_(*args, **options)
        if not ok:
            raise GitError(f"git {' '.join(map(str, args[:4]))}: {(err or out).strip()[-600:]}")
        return out.strip()

    def names(self, *args: object, cwd: Path | None = None) -> list[str]:
        """File names from a command that ends them with a zero byte, so that any name works."""
        ok, out, err = self.try_(*args, cwd=cwd)
        if not ok:
            raise GitError(f"git {' '.join(map(str, args[:4]))}: {err.strip()[-600:]}")
        return [n for n in out.split("\0") if n]

    def commit_of(self, name: str, cwd: Path | None = None) -> str:
        """The full hash of a branch or commit, or an empty string."""
        if cwd and cwd != self.root and name == "HEAD":
            if not (place := self.dir_of(cwd)):
                return ""
            name = f"worktrees/{place.name}/HEAD"  # every folder has its own HEAD
        return self._lookup.ask(name + "^{commit}")

    def tree(self, commit: str) -> str:
        if found := self._lookup.ask(commit + "^{tree}"):
            return found
        raise GitError(f"there is no commit {commit}")

    def contains(self, commit: str, other: str) -> bool:
        """Is ``other`` part of the history of ``commit``?"""
        if commit == other or (commit, other) in self._contained:
            return True
        yes = self.try_("merge-base", "--is-ancestor", other, commit)[0]
        if yes and len(commit) >= 40 and len(other) >= 40:
            self._contained.add((commit, other))
        return yes

    def dir_of(self, folder: Path) -> Path | None:
        """Where git keeps its data about a second working folder. None if it is not a working one."""
        try:
            place = folder / (folder / ".git").read_text(encoding="utf-8").removeprefix("gitdir:").strip()  # may be a relative path
            back = place / (place / "gitdir").read_text(encoding="utf-8").strip()
            return place if os.path.realpath(back) == os.path.realpath(folder / ".git") else None
        except OSError:
            return None

    def branch_of(self, folder: Path) -> str:
        """The branch that a second working folder is on, or an empty string."""
        place = self.dir_of(folder)
        text = (place / "HEAD").read_text(encoding="utf-8").strip() if place else ""
        if text == "ref: refs/heads/.invalid":  # a newer way to store branches, which only git can read
            return self.try_("symbolic-ref", "-q", "--short", "HEAD", cwd=folder)[1].strip()
        return text.removeprefix("ref: refs/heads/") if text.startswith("ref: ") else ""

    def close(self) -> None:
        self._lookup.close()

    def differs(self, a: str, b: str) -> list[str]:
        """Files that exist in ``b`` and are different or missing in ``a``."""
        return [] if a == b else self.names("diff", "--name-only", "--no-renames", "--diff-filter=d", "-z", a, b)

    # ---- work on commits -----------------------------------------------------------

    def merge(self, ours: str, theirs: str, message: str, base: str = "", parents: bool = True) -> tuple[str, list[str]]:
        """Merge two commits. Returns the new commit and the files that conflict, which then contain both versions."""
        if parents and self.contains(ours, theirs):
            return ours, []
        one, two, given = ours, theirs, [f"--merge-base={base}"] if base else []
        if base and version() < _WITH_BASE:
            one, two, given = *self._as_if_from(base, ours, theirs), []
        ok, out, err = self.try_("merge-tree", "--write-tree", "--name-only", "--no-messages", "-z", *given, one, two)
        parts = out.split("\0")
        if not re.fullmatch(r"[0-9a-f]{40,64}", parts[0]):
            raise GitError(f"git merge-tree: {err.strip()[-600:]}")
        clash = [] if ok else list(dict.fromkeys(p for p in parts[1:] if p))
        extra = ["-p", theirs] if parents else []
        return self("commit-tree", parts[0], "-p", ours, *extra, "-m", message), clash

    def _as_if_from(self, base: str, ours: str, theirs: str) -> tuple[str, str]:
        """The same contents with a history that begins at ``base``, so that git finds this base by itself."""
        root = self("commit-tree", self.tree(base), "-m", "base")
        return self("commit-tree", self.tree(ours), "-p", root, "-m", "ours"), self("commit-tree", self.tree(theirs), "-p", root, "-m", "theirs")

    def merge_base(self, a: str, b: str) -> str:
        ok, out, _ = self.try_("merge-base", a, b)
        return out.strip() if ok else ""

    def take_main(self, ours: str, main: str, merged: list[str], message: str) -> tuple[str, list[str]]:
        """Take in the newest main, in which the commits in ``merged`` may appear squashed or rebased.

        Git would see those as unrelated changes, and report conflicts that are
        not real or drop a change silently. So it is told what both sides
        already share: the old main plus the merged work.
        """
        if self.contains(ours, main):
            return ours, []
        clash: list[str] = []
        for head in merged:  # the newest version of what it was built on, in case this one is older
            ours, more = self.merge(ours, head, "Take in the merged version")
            clash += more
        base = self.merge_base(ours, main)
        for head in merged:
            base, _ = self.merge(base, head, "What both sides share", parents=False)
        ours, more = self.merge(ours, main, message, base=base if merged else "")
        return ours, list(dict.fromkeys([*clash, *more]))

    def own_commits(self, base: str, head: str) -> list[str]:
        """The task's own commits, oldest first. Merges made by Synapse do not count."""
        return self("rev-list", "--reverse", "--first-parent", "--no-merges", f"{base}..{head}").split()

    def own_files(self, base: str, head: str) -> list[str]:
        found: dict[str, None] = {}
        for commit in self.own_commits(base, head):
            for name in self.names("diff-tree", "--no-commit-id", "--name-only", "--no-renames", "-r", "-z", commit):
                found[name] = None
        return list(found)

    def replay(self, commits: list[str], onto: str) -> tuple[str, list[str]]:
        """Put single commits on top of another one."""
        clash: list[str] = []
        for commit in commits:
            message = self("log", "-1", "--format=%B", commit)
            onto, more = self.merge(onto, commit, message, base=commit + "^", parents=False)
            clash += more
        return onto, list(dict.fromkeys(clash))

    # ---- the main branch --------------------------------------------------------------

    def main_name(self, remote: bool) -> str:
        if remote:
            ok, out, _ = self.try_("symbolic-ref", "--short", "refs/remotes/origin/HEAD")
            if ok and "/" in out:
                return out.strip().split("/", 1)[1]
        for name in ("main", "master"):
            if self.commit_of(f"refs/remotes/origin/{name}" if remote else f"refs/heads/{name}"):
                return name
        return self.try_("symbolic-ref", "--short", "HEAD")[1].strip() or "main"

    def included(self, head: str, main: str) -> bool:
        """Does main already contain everything in ``head``, however it was merged?"""
        if self.contains(main, head):
            return True
        ok, out, _ = self.try_("merge-tree", "--write-tree", main, head)
        return ok and out.split()[0] == self.tree(main)


def version() -> tuple[int, ...]:
    """Empty if there is none."""
    program = shutil.which("git")
    return _version(program) if program and not mac.only_a_stub(program) else ()


@functools.cache
def _version(program: str) -> tuple[int, ...]:
    try:
        out = subprocess.run([program, "--version"], capture_output=True, text=True, **QUIET).stdout
    except OSError:
        return ()
    return tuple(int(n) for n in re.findall(r"\d+", out)[:2])
