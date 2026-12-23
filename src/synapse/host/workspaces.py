"""Each agent's own copy of the project, as a git worktree.

Only Synapse commits here. Every change of a workspace is written down before it
starts, so one that was cut off by a crash is completed before anything else.
"""

from __future__ import annotations

import glob
import json
import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from synapse.core.settings import ENV_FILE, items
from synapse.host import scan
from synapse.host.envfiles import EnvFiles
from synapse.host.git import Git, GitError

BRANCH = re.compile(r"synapse/work/(T\d+)-(\d+)$")
_MARK = re.compile(rb"^(?:<{7}|>{7})(?: |\r?$)", re.M)


class SecretFound(Exception):
    def __init__(self, found: list[scan.Found]) -> None:
        super().__init__("Something that looks like a key or password was found.")
        self.found = found


@dataclass
class Below:
    """Something that a task is built on, or that it should take in."""

    id: str
    head: str
    status: str  # "current", "done" (merged), "gone" (cancelled) or "open" (being changed again)


@dataclass
class Order:
    """What a workspace is needed for. A copy of the facts, so that slow work never looks at changing state."""

    agent: str
    task: str
    attempt: int
    title: str = ""
    looks: bool = False  # nothing will be changed: a job of the workflow, or a question to everyone
    commit: str = ""  # exactly this version, for a job that looks at someone's work
    base: str = ""
    saved: str = ""
    rebuild: bool = False
    stack: list[Below] = field(default_factory=list)
    has: dict[str, str] = field(default_factory=dict)
    takein: list[Below] = field(default_factory=list)
    main: bool = False  # take in the newest main


@dataclass
class Made:
    """The result of combining a task's own work with everything it needs. No files were touched."""

    head: str
    base: str
    has: dict[str, str]  # what it is built on -> the version that is included
    clash: list[str]
    under: str  # the same without the task's own work

    @property
    def stack(self) -> list[str]:
        return list(self.has)


def compose(git: Git, o: Order, head: str, main: str) -> Made:
    """Bring a task's work up to date with ``main`` and with what it is built on."""
    base, clash = o.base or main, []
    has = {b.id: o.has.get(b.id) or b.head for b in o.stack if b.status != "gone"}
    done = [b for b in o.stack if b.status == "done"]
    # You merged an older version than the one it was built on: the rest must not slip in with it.
    odd = any(not git.contains(b.head, has[b.id]) for b in done)
    if o.rebuild or odd or any(b.status == "gone" for b in o.stack):
        mine = git.own_commits(base, head)
        base = head = main
        for b in o.stack:
            if b.status in ("current", "open"):
                has[b.id] = b.head if b.status == "current" else has[b.id]
                head, more = git.merge(head, has[b.id], f"{o.task}: build on {b.id}")
                clash += more
        head, more = git.replay(mine, head)
        clash += more
    else:
        for b in [*o.stack, *o.takein]:
            if b.status == "current" and has.get(b.id) != b.head:
                head, more = git.merge(head, b.head, f"{o.task}: build on {b.id}")
                has[b.id], clash = b.head, clash + more
        if o.main or done:
            head, more = git.take_main(head, main, [b.head for b in done], f"{o.task}: update from main")
            clash += more
    for b in done:
        del has[b.id]
    under = main if git.contains(head, main) else base
    for i, version in has.items():
        under, _ = git.merge(under, version, f"Only {i}")
    return Made(head, base, has, list(dict.fromkeys(clash)), under)


class Workspaces:
    def __init__(self, git: Git, data: Path) -> None:
        self.git, self.data = git, data
        self.local = git.root / ".synapse" / "local"
        self._exclude: Path | None = None
        self.copy: list[str] = []
        self.link: list[str] = []
        self.allowed: set[str] = set()  # what you approved, although it looks like a secret
        self.env = EnvFiles(git.root, data, git)

    def of(self, agent: str) -> Path:
        return self.local / "worktrees" / agent

    @property
    def check(self) -> Path:
        return self.local / "check"

    def configure(self, settings: dict[str, str], allowed: list[str]) -> None:
        self.copy, self.link = items(settings.get("copy", "")), items(settings.get("link", ""))
        self.allowed = set(allowed)
        self.env.link = self.link

    # ---- creating and removing ---------------------------------------------------------

    def create(self, folder: Path, at: str) -> Path:
        """Make the workspace, or repair one that a crash left half made."""
        self._ignore_ourselves()
        if self._works(folder):
            self._finish_move(folder)
            return folder
        self.git.try_("worktree", "prune")
        if folder.exists():
            self._delete(folder)
        folder.parent.mkdir(parents=True, exist_ok=True)
        self.git("worktree", "add", "-q", "--force", "--detach", folder, at)
        self._note(folder)
        self._share(folder)
        return folder

    def _works(self, folder: Path) -> bool:
        return (folder / ".git").is_file() and bool(self.git.commit_of("HEAD", folder))

    def _ignore_ourselves(self) -> None:
        """In git's private list, so that your own files do not change."""
        if not self._exclude:
            self._exclude = Path(self.git("rev-parse", "--path-format=absolute", "--git-path", "info/exclude"))
        path = self._exclude
        text = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
        if "/.synapse/local/" not in text.split():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text.rstrip("\n") + ("\n" if text.strip() else "") + "/.synapse/local/\n", encoding="utf-8", newline="\n")

    def remove(self, folder: Path) -> None:
        """Links first: removing a folder that still has one can empty the original."""
        if folder.exists():
            self._delete(folder)
        self.git.try_("worktree", "prune")
        self._plan(folder).unlink(missing_ok=True)
        self._plan(folder).with_suffix(".at").unlink(missing_ok=True)

    def _delete(self, folder: Path) -> None:
        if self.local not in folder.parents:
            raise GitError(f"{folder} is not one of Synapse's folders")
        for path in _links(folder):
            _unlink(path)

        def writable(action: Any, path: str, _: Any) -> None:
            os.chmod(path, 0o700)  # git marks its files read-only, which Windows refuses to delete
            action(path)

        shutil.rmtree(folder, onexc=writable)

    # ---- shared and copied files ----------------------------------------------------------

    def _share(self, folder: Path) -> None:
        for name in self.copy:
            source, target = self.git.root / name, folder / name
            if source.is_file() and not ENV_FILE.search(name):
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
            elif source.is_dir():
                shutil.copytree(source, target, dirs_exist_ok=True, ignore=lambda _, names: [n for n in names if ENV_FILE.search(n)])
        for name in self.link:
            source, target = self.git.root / name, folder / name
            if source.is_dir() and not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                _link(source, target)
        self.env.share(folder)

    def share_env(self) -> None:
        """Your .env files or your choices changed: every agent sees that at once."""
        for folder in (self.local / "worktrees").glob("*"):
            if (folder / ".git").is_file():
                self.env.share(folder)

    def _ours(self) -> list[str]:
        """Everything except what was copied or linked in, which must never be committed."""
        return ["--", ".", *(f":(exclude,top){name}" for name in [*self.copy, *self.link, *self.env.files()])]

    # ---- moving a workspace to other code ----------------------------------------------------

    def _plan(self, folder: Path) -> Path:
        return self.data / "moves" / f"{folder.name}.json"

    def _at(self, folder: Path) -> dict[str, Any]:
        """What Synapse itself last put here: the task, the attempt, and the result it has to report."""
        try:
            return json.loads((self.data / "moves" / f"{folder.name}.at").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _move(self, folder: Path, branch: str, commit: str, **at: Any) -> dict[str, Any]:
        """Make the workspace hold exactly this commit. Everything in it must be saved already.

        ``at`` is written down with it, so that a repeated request after a crash
        gets the first answer instead of merging a second time.
        """
        before = self.git.commit_of("HEAD", folder)
        result = {**at.pop("result", {}), "stale": self.git.differs(before, commit) if before else []}
        plan = self._plan(folder)
        plan.parent.mkdir(exist_ok=True)
        plan.write_text(json.dumps({"branch": branch, "commit": commit, "at": {**at, "result": result}}), encoding="utf-8")
        self._finish_move(folder)
        for name in result["stale"]:
            # Python takes a compiled file for up to date if the size and the second fit, and then the tests would run the old code.
            if name.endswith(".py"):
                source = folder / name
                for old in (source.parent / "__pycache__").glob(f"{glob.escape(source.stem)}.*.pyc"):
                    old.unlink(missing_ok=True)
        return result

    def _finish_move(self, folder: Path) -> None:
        plan = self._plan(folder)
        try:
            goal = json.loads(plan.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        note = f"update {self._here(folder)} {goal['commit']}\n"
        if goal["branch"]:
            self.git("update-ref", "--stdin", text=f"update refs/heads/{goal['branch']} {goal['commit']}\n{note}")
            if self.git.branch_of(folder) != goal["branch"]:
                self.git("symbolic-ref", "HEAD", f"refs/heads/{goal['branch']}", cwd=folder)
        else:
            self.git("update-ref", "--no-deref", "--stdin", cwd=folder, text=f"update HEAD {goal['commit']}\n{note}")
        self.git("reset", "-q", "--hard", cwd=folder)
        self._share(folder)
        plan.with_suffix(".at").write_text(json.dumps(goal["at"]), encoding="utf-8")
        plan.unlink()

    def _here(self, folder: Path) -> str:
        """The private name for the last commit that Synapse itself made or put here."""
        return f"refs/synapse/at/{folder.name}"

    def _note(self, folder: Path) -> None:
        self.git("update-ref", self._here(folder), self.git.commit_of("HEAD", folder))

    def holds(self, folder: Path) -> tuple[str, int]:
        """The task and attempt whose branch this workspace is on."""
        found = BRANCH.search(f"refs/heads/{self.git.branch_of(folder)}")
        return (found[1], int(found[2])) if found else ("", 0)

    # ---- saving ----------------------------------------------------------------------------------

    def changes(self, folder: Path) -> list[str]:
        """Files that differ from the last save, whatever the agent did with git meanwhile."""
        at = self._here(folder)
        return list(dict.fromkeys([
            *self.git.names("diff", "--name-only", "--no-renames", "-z", at, *self._ours(), cwd=folder),
            *self.git.names("ls-files", "--others", "--exclude-standard", "-z", *self._ours(), cwd=folder),
        ]))  # fmt: skip

    def save(self, folder: Path, branch: str, message: str, aside: bool = False) -> str:
        """Commit everything and return the commit. Nothing is committed before it was scanned."""
        self._finish_move(folder)
        at = self.git.commit_of(self._here(folder))
        now = self.git.branch_of(folder)
        if self.git.commit_of("HEAD", folder) != at or (branch and now != branch):
            # The agent used git after all. Its commits become ordinary changes again, so that they are scanned too.
            if branch:
                self.git("update-ref", f"refs/heads/{branch}", at)
                self.git("symbolic-ref", "HEAD", f"refs/heads/{branch}", cwd=folder)
            else:
                self.git("update-ref", "--no-deref", "HEAD", at, cwd=folder)
        self.git("read-tree", "--reset", "HEAD", cwd=folder)  # whatever was staged does not matter
        if not (changed := self.changes(folder)):
            return at
        names = "\0".join(changed)  # by name, because git refuses to skip a path that is ignored anyway
        self.git("--literal-pathspecs", "add", "-A", "--pathspec-from-file=-", "--pathspec-file-nul", cwd=folder, text=names)
        if found := self._suspicious(folder):
            if not aside:
                self.git("read-tree", "--reset", "HEAD", cwd=folder)
                raise SecretFound(found)
            self._set_aside(folder, {f.path for f in found})
        if self.git.try_("diff", "--cached", "--quiet", cwd=folder)[0]:
            return at
        self.git("commit", "-q", "--no-verify", "-m", message, cwd=folder)
        self._note(folder)
        return self.git.commit_of("HEAD", folder)

    def _suspicious(self, folder: Path) -> list[scan.Found]:
        found = scan.in_diff(self.git("diff", "--cached", "--no-color", "--no-ext-diff", "--no-renames", "-U0", cwd=folder), self.env.secrets())
        for name in self.git.names("diff", "--cached", "--name-only", "--no-renames", "--diff-filter=AM", "-z", cwd=folder):
            path = folder / name
            if path.is_file() and (bad := scan.in_name(name, path.stat().st_size)):
                found.append(bad)
        return [f for f in found if f.print not in self.allowed]

    def _set_aside(self, folder: Path, names: set[str]) -> None:
        """You said that these must not be saved. They are moved to Synapse's private folder, not deleted."""
        for name in names:
            source = folder / name
            if source.exists():
                target = self.data / "set-aside" / folder.name / name
                target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(source, target) if source.drive == target.drive else shutil.move(source, target)
            self.git("reset", "-q", "HEAD", "--", name, cwd=folder)
            self.git.try_("checkout", "-q", "HEAD", "--", name, cwd=folder)

    def save_left(self, agent: str, task: str, aside: bool) -> str:
        """Save what a task left behind. Empty if this workspace never held it."""
        folder = self.of(agent)
        if not self._works(folder):
            return ""
        self._finish_move(folder)
        if self._empty(folder):
            return ""
        held, attempt = self._held(folder)
        head = self.save(folder, f"synapse/work/{held}-{attempt}" if held else "", f"{held or 'Leftover'}: work in progress", aside)
        return head if held == task else ""

    def _empty(self, folder: Path) -> bool:
        """Throw away what a job left in its copy. True if this copy was only there to look at."""
        if not self._at(folder).get("looks"):
            return False
        self.git("update-ref", "--no-deref", "HEAD", self.git.commit_of(self._here(folder)), cwd=folder)
        self.git("reset", "-q", "--hard", cwd=folder)
        self.git("clean", "-q", "-f", "-d", *self._ours(), cwd=folder)
        return True

    def _held(self, folder: Path) -> tuple[str, int]:
        """Like ``holds``, but not fooled when the agent switched branches."""
        at = self._at(folder)
        return (at["task"], at["attempt"]) if at.get("task") else ("", 0) if at else self.holds(folder)

    # ---- preparing a task ---------------------------------------------------------------------------

    def prepare(self, o: Order, main: str) -> dict[str, Any]:
        """Put a task into its agent's workspace, with everything it needs merged in."""
        folder = self.create(self.of(o.agent), main)
        at = self._at(folder)
        if (at.get("task"), at.get("attempt"), at.get("step")) == (o.task, o.attempt, "prepare"):
            return at["result"]
        held, attempt = ("", 0) if self._empty(folder) else self._held(folder)
        try:
            self.save(folder, f"synapse/work/{held}-{attempt}" if held else "", f"{held or 'Leftover'}: work in progress")
        except SecretFound:
            if held != o.task:
                raise
            # It came back because of this. The agent has to see its own files as they are to remove it.
            here = self.git.commit_of(self._here(folder))
            made = compose(self.git, o, here, main)
            if made.head != here:
                raise
            return self._stay(folder, o, made)
        if o.looks:
            return self._move(folder, "", o.commit or main, task=o.task, attempt=o.attempt, step="prepare", looks=True)
        here = self.git.commit_of("HEAD", folder)
        head = here if held == o.task and (not o.saved or self.git.contains(here, o.saved)) else o.saved or o.base or main
        return self._put(folder, o, compose(self.git, o, head, main), "prepare")

    def merge_in(self, o: Order, main: str) -> dict[str, Any]:
        """The agent is working and needs the newest finished version of something."""
        folder = self.create(self.of(o.agent), main)
        step = " ".join(["merge", *sorted(b.head for b in o.takein), main if o.main else ""])
        at = self._at(folder)
        if (at.get("task"), at.get("attempt"), at.get("step")) == (o.task, o.attempt, step):
            return at["result"]
        head = self.save(folder, f"synapse/work/{o.task}-{o.attempt}", f"{o.task}: work in progress")
        return self._put(folder, o, compose(self.git, o, head, main), step)

    def _stay(self, folder: Path, o: Order, made: Made) -> dict[str, Any]:
        """The next attempt goes on with exactly these files, saved or not."""
        branch = f"refs/heads/synapse/work/{o.task}-{o.attempt}"
        self.git("update-ref", branch, made.head)
        self.git("symbolic-ref", "HEAD", branch, cwd=folder)
        result = {"base": made.base, "saved": made.head, "stack": made.stack, "has": made.has, "clash": [], "stale": []}
        at = {"task": o.task, "attempt": o.attempt, "step": "prepare", "result": result}
        self._plan(folder).with_suffix(".at").write_text(json.dumps(at), encoding="utf-8")
        return result

    def _put(self, folder: Path, o: Order, made: Made, step: str) -> dict[str, Any]:
        clash = list(dict.fromkeys([*made.clash, *self._marked(made)]))
        result = {"base": made.base, "saved": made.head, "stack": made.stack, "has": made.has, "clash": clash}
        return self._move(folder, f"synapse/work/{o.task}-{o.attempt}", made.head, task=o.task, attempt=o.attempt, step=step, result=result)

    def _marked(self, made: Made) -> list[str]:
        """Files with conflict marks from an earlier attempt that nobody has resolved yet."""
        if made.head == made.under:
            return []
        changed = self.git.names("diff", "--name-only", "--no-renames", "--diff-filter=AM", "-z", made.under, made.head)
        ok, out, _ = self.git.try_("grep", "-l", "-z", "-I", "-E", "^(<{7}|>{7}) ", made.head, "--", *changed) if changed else (False, "", "")
        return [n.partition(":")[2] for n in out.split("\0") if n] if ok else []

    def marks_left(self, folder: Path, files: list[str]) -> list[str]:
        """Files that still contain conflict marks."""
        found = []
        for name in files:
            path = folder / name
            if path.is_file() and _MARK.search(path.read_bytes()):
                found.append(name)
        return found

    def sweep(self, over: set[str]) -> None:
        """Delete the work branches of merged tasks."""
        used = set(self.git("worktree", "list", "--porcelain").split())
        for ref in self.git("for-each-ref", "--format=%(refname)", "refs/heads/synapse/work/").split():
            found = BRANCH.search(ref)
            if found and found[1] in over and ref not in used:
                self.git.try_("branch", "-q", "-D", ref.removeprefix("refs/heads/"))


# ---- links to folders ------------------------------------------------------------------------------


def _link(source: Path, target: Path) -> None:
    if os.name == "nt":  # ordinary links need special rights on Windows, junctions do not
        import _winapi

        _winapi.CreateJunction(str(source), str(target))
    else:
        target.symlink_to(source, target_is_directory=True)


def _is_link(path: str) -> bool:
    return os.path.islink(path) or os.path.isjunction(path)


def _unlink(path: str) -> None:
    os.rmdir(path) if os.name == "nt" and os.path.isdir(path) else os.unlink(path)


def _links(folder: Path) -> list[str]:
    found = []
    for here, folders, files in os.walk(folder):
        for name in [*folders, *files]:
            if _is_link(path := os.path.join(here, name)):
                found.append(path)
        folders[:] = [f for f in folders if not _is_link(os.path.join(here, f))]
    return found

