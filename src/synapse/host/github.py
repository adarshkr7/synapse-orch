"""Pull requests and issues, through your own ``gh`` login. Agents never get to use it."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from typing import Any

from synapse.host.git import QUIET, Git, GitError

_OFFLINE = re.compile(r"connect|timed? ?out|could ?n.t resolve|could not resolve|no such host|reset by peer|TLS|unexpected EOF|network|HTTP 50[0234]|unable to access|could not read from remote", re.I)
_WHERE = re.compile(r"github\.com[:/]+([^/\s]+)/([^/\s]+?)(?:\.git)?/?$", re.I)
TIMEOUT = 120  # seconds for one gh command
_VIEW = "number,state,url,headRefOid,headRefName,statusCheckRollup"


class Offline(Exception):
    """The network, or GitHub, is not there right now. Everything is safe to try again."""


@dataclass
class PullRequest:
    number: int
    state: str  # OPEN, MERGED or CLOSED
    url: str
    head: str
    failed: list[tuple[str, str]]  # (name, link) of checks that failed


def command() -> list[str]:
    if given := os.environ.get("SYNAPSE_GH"):
        return json.loads(given)
    found = shutil.which("gh")
    return [found] if found else []


class GitHub:
    def __init__(self, git: Git, repo: str) -> None:
        self.git, self.repo = git, repo
        self._gh = command()

    @classmethod
    def find(cls, git: Git) -> tuple[GitHub | None, str]:
        """The project's GitHub repository, or why there is none to work with."""
        where = _WHERE.search(git.try_("config", "--get", "remote.origin.url")[1].strip())
        if not where:
            return None, ""
        if not command():
            return None, "This project is on GitHub, but the gh program is not installed, so finished work stays on this computer. Install it from https://cli.github.com"
        found = cls(git, f"{where[1]}/{where[2]}")
        try:
            found.run("auth", "status")
        except Offline:
            return found, ""
        except GitError:
            return None, "This project is on GitHub, but gh is not logged in, so finished work stays on this computer. Run: gh auth login"
        return found, ""

    def run(self, *args: object, text: str | None = None) -> str:
        name = f"gh {' '.join(map(str, args[:2]))}"
        try:
            done = subprocess.run(
                [*self._gh, *map(str, args)], cwd=self.git.root, input=None if text is None else text.encode(), capture_output=True,
                timeout=TIMEOUT, env={**os.environ, "GH_PROMPT_DISABLED": "1", "NO_COLOR": "1"}, **QUIET,
            )  # fmt: skip
        except subprocess.TimeoutExpired:
            raise Offline(f"{name} did not answer") from None
        out, err = (x.decode("utf-8", "replace").replace("\r\n", "\n") for x in (done.stdout, done.stderr))
        if done.returncode:
            problem = (err or out).strip()[-500:]
            # Without a word of explanation it did not even get to asking, for example on a computer that is overloaded.
            raise Offline(problem or f"{name} gave no answer") if not problem or _OFFLINE.search(problem) else GitError(f"{name}: {problem}")
        return out.strip()

    def _json(self, *args: object) -> Any:
        return json.loads(self.run(*args) or "null")

    def remote(self, *args: object) -> str:
        """A git command that talks to GitHub."""
        try:
            ok, out, err = self.git.try_(*args, timeout=300)
        except subprocess.TimeoutExpired:
            raise Offline(f"git {args[0]} did not finish within 5 minutes") from None
        if not ok:
            raise Offline(err.strip()[-500:] or f"git {args[0]} gave no answer") if not err.strip() or _OFFLINE.search(err) else GitError(err.strip()[-500:])
        return out.strip()

    # ---- pull requests ------------------------------------------------------------------

    def branch_at(self, branch: str) -> str:
        out = self.remote("ls-remote", "origin", f"refs/heads/{branch}")
        return out.split()[0] if out else ""

    def push(self, branch: str, head: str, was: str) -> None:
        """Move a branch, but only if it is still where Synapse saw it."""
        self.remote("push", "-q", "--no-verify", f"--force-with-lease=refs/heads/{branch}:{was}", "origin", f"{head}:refs/heads/{branch}")

    def delete(self, branch: str) -> None:
        if self.branch_at(branch):
            self.remote("push", "-q", "--no-verify", "origin", f":refs/heads/{branch}")

    @staticmethod
    def _read(found: dict[str, Any]) -> PullRequest:
        failed = []
        for c in found.get("statusCheckRollup") or []:
            if (c.get("conclusion") or c.get("state") or "") in ("FAILURE", "ERROR", "TIMED_OUT", "STARTUP_FAILURE"):
                failed.append((c.get("name") or c.get("context") or "check", c.get("detailsUrl") or c.get("targetUrl") or ""))
        return PullRequest(found["number"], found["state"], found["url"], found["headRefOid"], failed)

    def view(self, number: int) -> PullRequest:
        return self._read(self._json("pr", "view", number, "-R", self.repo, "--json", _VIEW))

    def find_pr(self, branch: str) -> PullRequest | None:
        """The newest pull request of a branch, for example one that was opened just before a crash."""
        found = self._json("pr", "list", "-R", self.repo, "--head", branch, "--state", "all", "--limit", 20, "--json", _VIEW)
        return self._read(max(found, key=lambda p: p["number"])) if found else None

    def open_ones(self) -> dict[int, PullRequest]:
        found = self._json("pr", "list", "-R", self.repo, "--state", "open", "--limit", 200, "--json", _VIEW)
        return {p["number"]: self._read(p) for p in found or []}

    def create(self, branch: str, base: str, title: str, body: str) -> PullRequest:
        self.run("pr", "create", "-R", self.repo, "--head", branch, "--base", base, "--title", title, "--body-file", "-", text=body)
        found = self.find_pr(branch)
        if not found:
            raise Offline("GitHub does not show the new pull request yet.")
        return found

    def edit(self, number: int, body: str) -> None:
        self.run("pr", "edit", number, "-R", self.repo, "--body-file", "-", text=body)

    def close(self, number: int, why: str) -> None:
        if self.view(number).state == "OPEN":
            self.run("pr", "close", number, "-R", self.repo, "--comment", why)

    def log_of(self, link: str) -> str:
        """The end of a failed check's output, if it ran on GitHub Actions."""
        run = re.search(r"/actions/runs/(\d+)", link)
        try:
            return self.run("run", "view", run[1], "-R", self.repo, "--log-failed")[-3000:] if run else ""
        except (GitError, Offline):
            return ""

    # ---- the repository and its issues ----------------------------------------------------------

    def is_public(self) -> bool:
        return self._json("repo", "view", self.repo, "--json", "visibility")["visibility"] == "PUBLIC"

    def protected(self, branch: str) -> bool | None:
        """Is the branch protected? None if GitHub does not tell."""
        try:
            return bool(self._json("api", f"repos/{self.repo}/branches/{branch}")["protected"])
        except (GitError, KeyError, TypeError):
            return None

    def issue(self, number: int) -> tuple[str, str, bool]:
        """(text, who wrote it, whether that person may change the repository)."""
        found = self._json("api", f"repos/{self.repo}/issues/{number}")
        who = found["user"]["login"]
        try:
            trusted = self._json("api", f"repos/{self.repo}/collaborators/{who}/permission")["permission"] in ("admin", "write")
        except GitError:
            trusted = False
        return f"{found['title']}\n\n{found.get('body') or ''}".strip(), who, trusted
