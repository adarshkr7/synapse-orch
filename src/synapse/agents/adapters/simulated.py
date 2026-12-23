"""An agent without any AI. It makes the same requests as a real one, so everything around it can be tried and tested."""

from __future__ import annotations

import argparse
import os
import random
import re
import time
from pathlib import Path
from typing import Any

from synapse.core.kernel import Refused
from synapse.core.router import _FILE
from synapse.host.wire import NotRunning, call

FILES = ["src/api.py", "src/auth.py", "src/config.py", "src/models.py", "src/storage.py", "tests/test_api.py", "tests/test_auth.py", "docs/guide.md"]
ANSWER = "I am a simulated agent, so there is no model behind me. A real agent answers here."
LESSONS = [
    "(simulated) Try every form with an empty field, because empty names were accepted before.",
    "(simulated) Run the edge case test before finishing, because it failed after harmless looking changes.",
    "(simulated) Keep dates in UTC inside the storage layer, and convert them only for display.",
]
STEPS = ["reading the code", "writing the change", "adding a test", "running the tests", "cleaning up"]


class Simulated:
    def __init__(self, data: Path, args: argparse.Namespace) -> None:
        self.data, self.args = data, args
        self.rng = random.Random(args.session)
        self.pace = float(os.environ.get("SYNAPSE_DEMO_PACE", "1"))
        self.me: dict[str, Any] = {}

    def ask(self, op: str, **kw: Any) -> dict[str, Any]:
        """Keeps trying while Synapse restarts, like a real session's hooks."""
        for _ in range(600):
            try:
                return call(self.data, op, timeout=None if op == "next" else 30, **kw)
            except NotRunning:
                time.sleep(0.1)
        raise SystemExit("Synapse is gone.")

    def rest(self, seconds: float) -> None:
        time.sleep(seconds * self.pace * self.rng.uniform(0.6, 1.4))

    def run(self) -> None:
        a = self.args
        self.ask("join", session=a.session, cli=a.code.split("-")[0], model="", code=a.code, pid=os.getpid())
        while text := self.ask("next", session=a.session)["text"]:
            try:
                self.work(text)
            except Refused:
                pass  # stopped, or the task went to someone else: end the turn

    def work(self, text: str) -> None:
        code = re.search(r"accept tool with code (\w+)", text)
        if code:
            self.rest(0.5)
            self.kind, self.name = re.search(r"You have a Synapse (question|task|job): (\w+)", text).groups()  # type: ignore[union-attr]
            asked = text.split("\n\n")[1]
            named = [f for f in dict.fromkeys(_FILE.findall(asked)) if "." in f]
            self.files = named or self.rng.sample(FILES, self.rng.randint(1, 3))
            looks = self.kind != "task"
            got = self.ask("accept", code=code[1], files=[] if looks else self.files, done_when="answered" if looks else "the change works and the tests pass")
            self.me = {"agent": got["agent"], "attempt": got["attempt"]}
            if self.kind == "job":
                self.job(text)
                return
        if self.kind != "task":
            self.rest(1.5)
            self.ask("finish", **self.me, summary=ANSWER)
            return
        blocked = []
        for file in self.files:
            try:
                self.ask("edit", session=self.args.session, files=[file])
                self.ask("report", **self.me, text=f"{self.rng.choice(STEPS)} in {file}")
                self.rest(2.5)
            except Refused as error:
                if "locked by" not in str(error):
                    raise
                blocked.append(file)
        if blocked:
            self.files = blocked
            if not self.ask("lock", **self.me, files=blocked)["granted"]:
                return  # ends the turn; Synapse wakes it when the files are free
            return self.work("")
        self.ask("finish", **self.me, summary="(simulated) Changed " + ", ".join(self.files))

    # ---- the jobs of the workflow, played ------------------------------------------------------

    def job(self, text: str) -> None:
        self.rest(2)
        what = re.search(r"You have a Synapse job: \w+\. (\w+)", text)[1]  # type: ignore[index]
        {"Plan": self.plan, "Verify": self.verify, "Grade": self.grade, "Turn": self.lessons}[what](text)

    def plan(self, text: str) -> None:
        prompt = text.split("What the user asked:\n", 1)[1].split("\n\nLook at the project")[0].strip()
        if re.match(r"(?:please )?(?:tell|explain|describe|show)\b|i wonder", prompt, re.I):
            self.ask("reply", **self.me, text=ANSWER)
            return
        parts = [p.strip(" .-*") for p in re.split(r"\n+|;|,? and (?=\w+ )|, (?=\w+ )", prompt)]
        parts = [p for p in parts if len(p.split()) > 1]
        if 1 < len(parts) <= 8:
            for i, part in enumerate(parts, 1):
                last = i == len(parts) > 2  # one that waits for the others, so that there is something to see
                self.ask("plan", **self.me, text=part, done_when="(simulated) it works when someone tries it", after="1" if last else "none")
                self.rest(0.4)
        self.ask("finish", **self.me, summary="(simulated) everything in the prompt works when someone tries it")

    def verify(self, text: str) -> None:
        name = re.search(r"Verify (\w+)", text)[1]  # type: ignore[index]
        self.ask("report", **self.me, text="running it and trying unusual input")
        self.rest(3)
        if "What was found last time" not in text and self.rng.random() < float(os.environ.get("SYNAPSE_DEMO_PROBLEMS", "0.25")):
            self.ask("finding", **self.me, about=name, problem="(simulated) An empty name is accepted, but it should be refused.",
                     evidence="(simulated) ran: python app.py --name ''   it printed: Hello !")  # fmt: skip
            self.ask("verdict", **self.me, answer="fail", text="(simulated) Started it and tried an empty and a very long name.")
            return
        self.ask("verdict", **self.me, answer="pass", text="(simulated) Started it and tried an empty and a very long name. Both are handled.")

    def grade(self, text: str) -> None:
        self.ask("report", **self.me, text="comparing everything with the prompt")
        self.rest(3)
        self.ask("verdict", **self.me, answer="pass", text="(simulated) Every part of the prompt is there, and the parts work together.", grade=str(self.rng.randint(7, 10)))

    def lessons(self, text: str) -> None:
        self.rest(2)
        for lesson in self.rng.sample(LESSONS, len(LESSONS)):
            try:
                self.ask("lesson", **self.me, text=lesson, replaces="none")
                break
            except Refused:
                continue  # there is one like it already
        self.ask("finish", **self.me, summary="(simulated) Looked at what went wrong.")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("data", type=Path)
    for name in ("session", "code"):
        parser.add_argument("--" + name, default="")
    args = parser.parse_args()
    Simulated(args.data, args).run()


if __name__ == "__main__":
    main()
