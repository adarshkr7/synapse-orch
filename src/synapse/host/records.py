"""The project's records: readable files made from the log, which travel with the repository.

They reach ``main`` through one standing pull request from ``synapse/records``.
Your own folder is never touched.
"""

from __future__ import annotations

import os
import re
import time
import traceback
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, Any

from synapse.core import workflow
from synapse.core.settings import COMMANDS, SETTINGS, problem, value
from synapse.core.state import DONE, RULES, State
from synapse.core.texts import cut
from synapse.host import mac, scan

if TYPE_CHECKING:
    from synapse.host.service import Service
    from synapse.host.work import RealWork

BRANCH = "synapse/records"
FOLDER = ".synapse"
EVERY = 600  # seconds between two updates
PUBLIC = "records:public"
README = """# Records of the work done with Synapse

Made by Synapse, which lets several AI coding agents work on this project together.
These files are generated, so changes made here by hand are lost. Add to them with `/note`, `/decision` and `/config` in Synapse.

- `goal.md`: the current goal, and earlier ones
- `report.md`: what is done, in progress and blocked
- `decisions.md`: choices made, with reasons
- `knowledge.md`: conventions, findings and known problems
- `attempts.md`: ideas that were tried, and how they turned out
- `team.md`: the agents, and what each has worked on
- `conversations/`: one file per day
- `asks/`: one file per prompt: its tasks, what was verified and graded, and what was not
- `tasks/`: one file per task
- `config.toml`: a copy of the settings
"""


def private(text: str, root: Path) -> str:
    """Fit to be seen by others: no keys, and nothing about where your folders are."""
    text = scan.redact(text)
    for folder, short in ((root, "."), (Path.home(), "~")):
        for spelling in {str(folder), folder.as_posix(), str(folder).replace("\\", "\\\\")}:
            text = re.sub(re.escape(spelling), lambda _, s=short: s, text, flags=re.I if os.name == "nt" or mac.MAC else 0)
    return text


def _line(text: str, limit: int = 1500) -> str:
    return cut(" ".join(text.split()), limit)


def _when(at: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(at))


class Conversation:
    """What was said, one list of lines per day. Follows the log, so that it is read only once."""

    def __init__(self) -> None:
        self.days: dict[str, list[str]] = {}
        self.goals: list[str] = []
        self._asks: dict[str, str] = {}  # your prompts
        self._said: dict[str, str] = {}  # what an agent said at the end of a task, until it is clear what became of it

    def add(self, events: list[Any]) -> None:
        for e in events:
            try:
                line = self._say(e.kind, e.data, e.ts)
            except KeyError:  # the event is already decided and saved, so a line that cannot be written must not stop anything
                traceback.print_exc()
                continue
            if line:
                day, clock = _when(e.ts).split()
                self.days.setdefault(day, []).append(f"- {clock} {line}")

    def _say(self, kind: str, d: dict[str, Any], ts: float) -> str:
        match kind:
            case "ask.created":
                self._asks[d["id"]] = d["text"]
                return "" if d.get("unplanned", "").startswith("it looked") else f"**You** ({d['id']}): {_line(d['text'])}"
            case "ask.planned" if d.get("by") and d.get("done_when"):
                return f"**{d['by']}** planned {d['id']}. It is done when: {_line(d['done_when'])}"
            case "ask.planned" | "ask.ungraded" if d.get("why"):
                return f"**{d['id']}** was not {'planned' if kind == 'ask.planned' else 'graded'}: {_line(d['why'])}"
            case "ask.graded":
                return f"**{d['by']}** grades {d['id']} {d['grade']} of 10{'' if d['ok'] else ', not fulfilled'}: {_line(d['text'])}"
            case "task.verified":
                return f"**{d['by']}** verified {d['id']}: {_line(d['text'])}"
            case "task.unverified":
                return f"**{d['id']}** is not verified: {_line(d['why'])}"
            case "job.finding":
                about, what, proof = d["found"]
                return f"**{d.get('by') or 'An agent'}** found a problem in {about}: {_line(what, 600)} (evidence: {_line(proof, 600)})"
            case "task.written":
                return f"**{d['id']}** has new lessons for you to decide about: {_line(' / '.join(x['text'] for x in d['words']))}"
            case "task.created" if d.get("kind"):
                return ""
            case "task.created" if d.get("ask"):
                return "" if d["text"] == self._asks.get(d["ask"]) else f"**{d['id']}**, part of {d['ask']}: {_line(d['text'])}"
            case "task.created":
                return f"**You** ({'to everyone, ' if d.get('group') else ''}{d['id']}): {_line(d['text'])}"
            case "task.progress":
                return f"**{d.get('agent', 'An agent')}** ({d['id']}): {_line(d['text'])}"
            case "task.checking" if d.get("summary"):
                self._said[d["id"]] = d["summary"]
            case "task.done" if d["id"].startswith("T") and (d.get("unchanged") or d.get("summary")):
                said = d.get("summary") or self._said.pop(d["id"], "")
                self._said.pop(d["id"], None)
                return f"**{d.get('agent') or d['id']}** replies ({d['id']}): {' '.join(said.split())}" if said else ""  # in full: it is all there is
            case "task.passed" | "task.returned" | "task.held" | "task.queued" | "task.cancelled" if said := self._said.pop(d["id"], ""):
                return f"**{d['id']}**: {_line(said)}"
            case "question.asked":
                return f"**{d['agent']}** asks: {_line(d['text'])}"
            case "question.answered":
                return f"**You** answer: {_line(d['text'])}"
            case "message.sent" if d["from"] != "synapse":
                return f"**{d['from']}** to **{d['to']}**: {_line(d['text'].split(': ', 1)[-1])}"
            case "goal.set" if d["text"]:
                self.goals.append(f"- {_when(ts)}: {_line(d['text'])}")
                return f"**You** set the goal: {_line(d['text'])}"
            case "note.saved":
                return f"**{d['who']}** ({d['kind']}): {_line(d['text'])}"
        return ""


def render(s: State, talk: Conversation, root: Path) -> dict[str, str]:
    """File name -> text."""
    from synapse.tui import views

    def notes(*kinds: str) -> str:
        return "\n".join(f"- {_when(at)}, {who}: {_line(text)}" for at, who, kind, text in s.notes if kind in kinds) or "Nothing yet."

    files = {
        "README.md": README,
        "goal.md": f"# Goal\n\n{s.goal or 'None at the moment.'}\n" + ("\n## Goals so far\n\n" + "\n".join(talk.goals) + "\n" if talk.goals else ""),
        "decisions.md": f"# Decisions\n\n{notes('decision')}\n",
        "knowledge.md": f"# Knowledge\n\n{notes('note', 'finding')}\n",
        "attempts.md": f"# Ideas that were tried\n\n{notes('attempt')}\n",
        "report.md": "# Report\n\n```\n" + views.report(s, 0).plain + "\n```\n",
        "config.toml": "# A copy of the settings. Change them with /config in Synapse; editing this file has no effect.\n"
        + "".join(f"{name} = {_toml(value(s.settings, name))}\n" for name in SETTINGS),
    }
    team = ["# Agents", ""]
    for a in s.agents.values():
        team.append(f"- **{a.code}** ({' '.join(filter(None, [a.cli, a.model]))}){': ' + _line(a.role, 200) if a.role else ''}. {a.done} tasks finished: {', '.join(a.history[-20:]) or 'none yet'}")
    files["team.md"] = "\n".join(team) + "\n"
    for day, lines in talk.days.items():
        files[f"conversations/{day}.md"] = f"# {day}\n\n" + "\n".join(lines) + "\n"
    for a in s.asks.values():
        files[f"asks/{a.id}.md"] = _ask(s, a)
    for t in s.tasks.values():
        if not t.job and not t.group and (not t.question or t.reply):
            files[f"tasks/{t.id}.md"] = _task(s, t)
    return {name: private(text, root) for name, text in files.items()}


def _toml(text: str) -> str:
    import json

    return json.dumps(text, ensure_ascii=False)


def _found(remarks: list[list[str]]) -> str:
    return "\n".join(f"- {about}: {_line(what, 600)}\n  - Evidence: {_line(proof, 600)}" for about, what, proof in remarks)


def _ask(s: State, a: Any) -> str:
    parts = [f"# {a.id}", a.text.strip()]
    state = {"done": "done", "now": "under way", "next": "comes later", "out": "left out", "yours": "waits for you"}
    parts.append("\n".join(f"- {workflow.NAMES[x.name]}: {state[x.how]}{f'. {_line(x.text, 600)}' if x.text else ''}" for x in workflow.steps(s, a)))
    if a.done_when:
        parts.append(f"Counts as done when: {_line(a.done_when)}")
    if tasks := workflow.tasks(s, a):
        rows = [f"- [{t.id}](../tasks/{t.id}.md), {t.status}{f', {t.agent}' if t.agent else ''}: {_line(t.text, 300)}" + (f" ({look})" if (look := workflow.verdict_on(s, t)) else "") for t in tasks]
        parts.append("## Tasks\n\n" + "\n".join(rows))
    if a.verdict:
        parts.append(f"## Grade\n\n{workflow.grade_of(s, a)[:1].upper()}{workflow.grade_of(s, a)[1:]}. {a.graded_by} says: {_line(a.verdict)}")
    if a.remarks:
        parts.append(_found(a.remarks))
    return "\n\n".join(parts) + "\n"


def _task(s: State, t: Any) -> str:
    rows = [("Status", t.status), ("Agent", t.agent or ""), ("Pull request", t.url), ("GitHub issue", f"#{t.issue}" if t.issue else ""), ("Part of", t.ask),
            ("Counts as done when", _line("; ".join(filter(None, [t.wanted, t.done_when])))),
            ("Files", ", ".join(t.changed or t.files)), ("Checks", t.result),
            ("Verified", workflow.verdict_on(s, t)), ("Tried", _line(t.tried)), ("Tested together with", ", ".join(t.tested_with)), ("Reason", _line(t.message, 600))]  # fmt: skip
    parts = [f"# {t.id}", t.text.strip(), "\n".join(f"- {k}: {v}" for k, v in rows if v)]
    if t.summary:
        parts.append(f"## {'Reply' if t.reply else 'Result'}\n\n{t.summary}")
    if t.kind == RULES and t.parts:
        parts.append("## Lessons\n\n" + "\n".join(f"- {_line(x['text'])}" for x in t.parts))
    if t.remarks:
        parts.append("## Found by others\n\n" + _found(t.remarks))
    if t.notes:
        parts.append("## Progress\n\n" + "\n".join(f"- {_when(at)}, {who}: {_line(text)}" for at, who, text in t.notes))
    return "\n\n".join(parts) + "\n"


def together(old: str, new: str) -> str:
    """Lists keep the entries that someone else's Synapse, or an earlier one, has added."""
    mine = set(new.splitlines())
    kept = [line for line in old.splitlines() if line.startswith("- 2") or re.match(r"- \d\d:\d\d ", line)]
    kept = [line for line in kept if line not in mine]
    if not kept:
        return new
    head, _, rest = new.partition("\n\n")
    return f"{head}\n\n" + "\n".join(kept) + "\n" + rest.replace("Nothing yet.\n", "")


_LISTS = re.compile(r"^(?:decisions|knowledge|attempts)\.md$|^conversations/")


async def keep(work: RealWork, now: bool = False) -> None:
    """Bring the records up to date if there is something new, at most every ten minutes."""
    async with work.recording:
        await _keep(work, now)


async def _keep(work: RealWork, now: bool) -> None:
    s, service = work.state, work.service
    if s.shut_down and not now or not any(t.status == DONE for t in s.tasks.values()) and not s.goal and not s.notes:
        return
    every = float(os.environ.get("SYNAPSE_RECORDS", EVERY))
    if not now and time.monotonic() - work.recorded_at < every or work.recorded_seq == s.seq:
        return
    files = render(s, service.talk, service.root)
    if value(s.settings, "records") == "local":
        folder = service.data / "records"
        for name, text in files.items():
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_text(text, encoding="utf-8")
        work.recorded_at, work.recorded_seq = time.monotonic(), s.seq
        return
    if work.github and PUBLIC not in s.allowed and await work._step(work.github.is_public) and PUBLIC not in s.allowed:
        # Looked up every time, because you may change it. You may also have said yes during the lookup.
        text = "This repository is public. May the records of your work, with every prompt, answer and report, be put there as a pull request? " \
               f"Look at them first: {_preview(service, files)} . If you deny, they stay on this computer."  # fmt: skip
        service.handle("need", {"kind": "records", "text": text, "data": {"allow": [PUBLIC]}})
        return
    seq, main = s.seq, await work._newest()
    commit = await work._step(_commit, work, files, main)
    if commit:
        await _publish(work, commit)
    work.recorded_at, work.recorded_seq = time.monotonic(), max(seq, s.seq if commit else seq)


def _preview(service: Service, files: dict[str, str]) -> Path:
    folder = service.data / "preview"
    for name, text in files.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text, encoding="utf-8")
    return folder


def _commit(work: RealWork, files: dict[str, str], main: str) -> str:
    """One commit on the newest main, made without touching any folder. Empty if nothing is new."""
    git = work.git
    index = {"GIT_INDEX_FILE": str(work.service.data / "records.index")}
    git("read-tree", main, env=index)
    there = set(git.names("ls-tree", "-r", "-z", "--name-only", main, f"{FOLDER}/"))
    for name, text in files.items():
        path = f"{FOLDER}/{name}"
        if path in there and _LISTS.search(name):
            text = together(git("show", f"{main}:{path}"), text)
        blob = git("hash-object", "-w", "--stdin", text=text)
        git("update-index", "--add", "--cacheinfo", f"100644,{blob},{path}", env=index)
    tree = git("write-tree", env=index)
    before = git.commit_of(f"refs/heads/{BRANCH}")
    if tree == git.tree(main) or (before and git.tree(before) == tree):
        return ""
    # The report alone changes all the time. It is worth a new version only together with something else.
    names = git.names("diff", "--name-only", "-z", before or main, tree)
    if before and set(names) <= {f"{FOLDER}/report.md", f"{FOLDER}/team.md"}:
        return ""
    commit = git("commit-tree", tree, "-p", main, "-m", "Update the Synapse records")
    git("update-ref", f"refs/heads/{BRANCH}", commit)
    return commit


async def _publish(work: RealWork, commit: str) -> None:
    hub = work.github
    if not hub:
        return

    def publish() -> int:
        there = hub.branch_at(BRANCH)
        if there != commit:
            hub.push(BRANCH, commit, there)
        found = hub.find_pr(BRANCH)
        if not found or found.state != "OPEN":
            body = "The conversation, decisions, findings and task results since the last merge. Merge it whenever you like; Synapse keeps it up to date."
            found = hub.create(BRANCH, work.branch, "Synapse records", body)
        return found.number

    work.service.handle("records", {"pr": await work._step(publish)})


def read_settings(service: Service) -> None:
    """A project that was already used with Synapse brings its settings along. Commands in it need your yes first."""
    s, path, mark = service.kernel.state, service.root / FOLDER / "config.toml", service.data / "config-read"
    if mark.exists() or s.settings or s.tasks or not path.is_file():
        return
    mark.touch()
    try:
        found = {k: v for k, v in tomllib.loads(path.read_text(encoding="utf-8")).items() if k in SETTINGS and isinstance(v, str) and v != SETTINGS[k][0] and not problem(k, v)}
    except (OSError, ValueError):
        return
    for name, text in found.items():
        if name not in COMMANDS:
            service.handle("config", {"name": name, "value": text})
    if commands := {k: v for k, v in found.items() if k in COMMANDS}:
        listed = "; ".join(f"{k}: {v}" for k, v in commands.items())
        service.handle("need", {"kind": "config", "text": f"This project's .synapse/config.toml sets commands that would run on your computer. Use them? {listed}", "data": {"settings": commands}})
