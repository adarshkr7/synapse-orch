"""The steps between your prompt and your review: what is next, who may do it, and what is missing.

Only facts about the state. The kernel decides with them, and both interfaces
show them, so they always say the same. ARCHITECTURE.md, section 9.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from synapse.core.settings import items, value
from synapse.core.state import (
    ACTIVE, ASSIGNED, CANCELLED, CHECKED, CHECKING, DEPTH, DONE, HELD, IN_REVIEW, JUDGE, LESSONS, OFFERED, OVER, PASSED, PLAN, QUEUED, RULES, VERIFY, Agent, Ask, State, Task,
)  # fmt: skip

MOST_TASKS = 8  # from one ask
VERIFY_ROUNDS, JUDGE_ROUNDS = 2, 1  # how often work is sent back before you decide
NOBODY, BUSY = 600, 3600  # seconds until a step is left out
MOST_LESSONS, NEW_LESSONS, LESSON_LENGTH = 15, 3, 200
ENOUGH_MISTAKES = 3
OFF = "this step is switched off"


# ---- is it a question? ----------------------------------------------------------------

_SENTENCE = re.compile(r"[^.!?\n]+(?:\.(?=\S)[^.!?\n]*)*[.!?]*")
_WHO = r"(?:you|we|i|they|he|she|it|there|the|this|that|these|those|any|all|your|our|my|some|somebody|someone|anybody|anyone|everybody|everyone|\w+s)"
_OPENS = re.compile(
    rf"(?:and |so |but |ok |okay |hey |hi |well |also )*(?:(?:who|whom|whose|which|why|how|what)(?:'s|’s)?\b|(?:where|when)(?:'s|’s| (?:is|are|was|were|do|does|did|will|can|could|should|has|have))\b"
    rf"|(?:is|are|was|were|does|did|has|am|isn't|aren't|don't|doesn't|didn't|should|may|might|must) {_WHO}\b|(?:do|have) (?:you|we|they|i)\b)",  # "do the migration" is an order
    re.I,
)  # fmt: skip
_REQUEST = re.compile(r"(?:.*[,;:] *)?(?:(?:hi|hey|ok|okay|and|so|please|then)[, ]+)*(?:can|could|would|will|won't|can't|may i ask you to|(?:do|would) you mind)\b(?: (?:you|we|someone|somebody|i))?(?: (?:please|also|just|maybe|quickly))*(?: (\w+))?", re.I)
_TELLS = frozenset("tell explain describe say show list name summarize summarise answer remember see hear read find confirm recommend suggest compare".split())
_UNCLEAR = re.compile(r"(?:how about|what about|why don't (?:you|we)|why not|what if you)\b", re.I)
_TAG = re.compile(r"[,;] *(?:ok|okay|right|please|alright|all right|yes|yeah|got it|deal|can you|could you|will you)\s*\?+$", re.I)


def is_question(text: str) -> bool:
    """Only the clear cases. For everything else, the agent that gets it decides."""
    text = " ".join(text.split("\n")).strip() if len(text) <= 600 else ""
    sentences = [s.strip(" \t\"'`-*") for s in _SENTENCE.findall(text)]
    sentences = [s for s in sentences if re.search(r"\w", s)]
    if not sentences:
        return False
    kinds = [_kind(s) for s in sentences]
    return "request" not in kinds and (kinds[0] == "question" or kinds[-1] == "question")


def _kind(sentence: str) -> str:
    asks = sentence.endswith("?")
    if _UNCLEAR.match(sentence) or _TAG.search(sentence):
        return "request"
    if (found := _REQUEST.match(sentence)) and (asks or found.start() == 0):
        verb = (found[1] or "").lower()
        if verb in _TELLS:
            return "question"
        return "request" if re.search(r"\b(?:you|we|someone|somebody|please)\b", found[0], re.I) else "question" if asks else ""
    return "question" if asks or _OPENS.match(sentence) else ""


# ---- which steps there are ----------------------------------------------------------------


def on(s: State, step: str) -> bool:
    return value(s.settings, "workflow") != "direct" and step not in items(value(s.settings, "skip"))


def tasks(s: State, a: Ask) -> list[Task]:
    return [s.tasks[t] for t in a.tasks]


def over(s: State, a: Ask) -> bool:
    return a.cancelled or bool(a.tasks) and all(t.status in OVER for t in tasks(s, a))


def job_of(s: State, kind: str, about: str) -> Task | None:
    """The unfinished job of this kind about a task or an ask."""
    return next((t for t in s.tasks.values() if t.kind == kind and t.about == about and t.status not in OVER), None)


def dispute(s: State, name: str) -> int:
    """The number of your open decision about work that a verifier or judge still finds fault with."""
    return next((n for n, x in s.approvals.items() if x.kind == "findings" and name in (x.task, x.data.get("ask"))), 0)


def looked_at(s: State, t: Task) -> bool:
    """Somebody verified this version, or it is known why not."""
    return t.status in OVER or bool(t.verified or t.unverified) and not dispute(s, t.id)


def wants_judge(s: State, a: Ask) -> bool:
    return on(s, JUDGE) and sum(t.status != CANCELLED for t in tasks(s, a)) > 1


def wants_score(s: State) -> bool:
    return bool(value(s.settings, "score")) and value(s.settings, "workflow") != "direct"


def complete(s: State, a: Ask) -> bool:
    """Everything is written, tested and looked at, and there is still something to merge."""
    all_of_it = tasks(s, a)
    return any(t.status in CHECKED for t in all_of_it) and all(
        t.status in OVER or s.current(t) and not s.outdated(t) and looked_at(s, t) for t in all_of_it
    )


def cleared(s: State, t: Task) -> bool:
    """May you be asked to look at this finished work?"""
    a = s.asks.get(t.ask)
    if not a:
        return True
    if not looked_at(s, t) or dispute(s, a.id):
        return False
    if a.grade is not None or a.ungraded or not (wants_judge(s, a) or wants_score(s) and not a.commit):
        return True
    return any(o.status == HELD for o in tasks(s, a)) or t.id in awaited(s)


def awaited(s: State) -> set[str]:
    """Finished tasks that someone cannot go on without before you merge them. They must not wait for a grade."""
    found: set[str] = set()
    for t in s.tasks.values():
        if t.status == QUEUED and len(below := s.below(t, t.deps)) > DEPTH:
            found |= below
    for c in s.claims.values():
        task = s.tasks[c.task]
        newer = s.newer(task, c.paths)
        if newer and len(below := s.below(task, newer)) > DEPTH:
            found |= below
    return found


# ---- who may do a job ------------------------------------------------------------------------


def barred(s: State, j: Task) -> set[str]:
    """Agents that must not get this job, because they would look at their own work, or gave up on it."""
    if j.kind == VERIFY:
        return {*j.without, *s.tasks[j.about].workers}
    if j.kind == JUDGE:
        return {*j.without, *writers(s, s.asks[j.about])}
    return set(j.without)


def writers(s: State, a: Ask) -> set[str]:
    return {w for t in tasks(s, a) for w in t.workers}


def candidates(s: State, j: Task) -> list[Agent]:
    no = barred(s, j)
    return [a for a in s.present() if a.code not in no and j.pinned in (None, a.code)]


def available(a: Agent) -> bool:
    return not (a.stopped or a.paused or a.with_you) and (not a.closed or a.opening)


def kept_out(s: State, t: Task) -> str:
    """The one agent that gets no task of an ask with several, so that someone is left to judge it."""
    a, able = s.asks.get(t.ask), [x for x in s.present() if available(x)]
    if not a or t.pinned or len(a.tasks) < 2 or len(able) < 3 or not on(s, JUDGE):
        return ""
    wrote = writers(s, a) | {o.agent for o in tasks(s, a) if o.status in ASSIGNED and o.agent}
    clean = [x for x in able if x.code not in wrote]
    return max(clean, key=lambda x: (suits_role(x, JUDGE) or suits_role(x, VERIFY), x.joined_at, x.code)).code if clean else ""


_ROLES = {
    PLAN: re.compile(r"\b(?:plan|orchestrat|architect)", re.I),
    VERIFY: re.compile(r"\b(?:verif|review|qa\b|check(?:s|er|ing)?\b)", re.I),
    JUDGE: re.compile(r"\b(?:judg|grad(?:e|es|ing)\b|evaluat)", re.I),
    LESSONS: re.compile(r"\b(?:lesson|memory|learn)", re.I),
}


def suits_role(a: Agent, kind: str) -> bool:
    return bool(_ROLES[kind].search(a.role))


def nobody(s: State, j: Task) -> str:
    """Why this job can never be done with the agents that are connected, or an empty string."""
    if not on(s, j.kind):
        return OFF
    team = [a for a in s.present() if not a.closed or a.opening]
    if j.kind == PLAN and len(team) == 1 and not j.pinned:
        return "only one agent is connected"
    if not s.present() and j.kind in (PLAN, LESSONS) or candidates(s, j):
        return ""
    if j.without:
        return f"{' and '.join(j.without)} gave up"
    return "no other agent is connected" if len(s.present()) < 2 else "every other agent has worked on it"


def pointless(s: State, j: Task) -> str:
    """Why nobody needs the result of this job any more."""
    if j.kind == VERIFY:
        t = s.tasks[j.about]
        if t.status not in CHECKED:
            return f"{t.id} is {'over' if t.status in OVER else 'being changed again'}."
        return f"{t.id} has changed." if t.verified or t.unverified else ""
    if j.kind in (JUDGE, PLAN):
        a = s.asks[j.about]
        if over(s, a):
            return f"{a.id} is over."
        return f"{a.id} is being changed again." if j.kind == JUDGE and (a.commit != j.commit or a.grade is not None or a.ungraded) else ""
    return ""


def lessons_due(s: State) -> bool:
    if not on(s, LESSONS) or job_of(s, LESSONS, ""):
        return False
    return sum(ENOUGH_MISTAKES if who == "you" else 1 for _, _, who, _ in s.mistakes) >= ENOUGH_MISTAKES


# ---- for people to read ------------------------------------------------------------------------


@dataclass(slots=True)
class Step:
    name: str  # plan, work, verify, judge, you, lessons
    how: str  # done, now, next, out (left out) or yours
    text: str


STANDS = {OFFERED: "handed out", QUEUED: "waiting", CHECKING: "being tested", HELD: "on hold"}
NAMES = {PLAN: "Plan", "work": "Work", VERIFY: "Verify", JUDGE: "Grade", "you": "You", LESSONS: "Learn"}


def verdict_on(s: State, t: Task) -> str:
    """One line about whether this version was verified. Empty as long as that is open, or if nobody was asked to."""
    if t.verified:
        since = "; since then only other finished work was merged in, and all tests passed again" if t.head and t.verified_at != t.head else ""
        return f"verified by {t.verified}{since}"
    return f"not verified: {t.unverified}" if t.unverified else ""


def grade_of(s: State, a: Ask) -> str:
    """One line about the grade. Empty if there will be none, for example for a single task."""
    if a.grade is not None:
        late = f", before {', '.join(a.changed)} changed" if a.changed else ""
        return f"graded {a.grade} of 10 by {a.graded_by}{'' if a.fulfilled else ', not fulfilled'}{late}"
    if a.ungraded:
        return f"not graded: {a.ungraded}"
    if sum(t.status != CANCELLED for t in tasks(s, a)) < 2:
        return ""
    if not on(s, JUDGE):
        return f"not graded: {OFF}"
    if held := [t.id for t in tasks(s, a) if t.status == HELD]:
        return f"not graded yet: {', '.join(held)} of the same prompt is on hold"
    return "not graded yet"


def score_of(a: Ask) -> str:
    return f"score {a.score}" + (f", before {a.score_before}" if a.score_before else "") if a.score else ""


def steps(s: State, a: Ask) -> list[Step]:
    """The six steps of a prompt, and how far each one is."""
    mine = tasks(s, a)
    live = [t for t in mine if t.status != CANCELLED]
    found: list[Step] = []

    planning = job_of(s, PLAN, a.id)
    if planning:
        who = f"{planning.agent} plans it" if planning.status == ACTIVE else "waits for your approval" if planning.status == HELD else "waits for an agent that plans it"
        found.append(Step(PLAN, "yours" if planning.status == HELD else "now", who))
    elif a.parts:
        found.append(Step(PLAN, "yours", f"{len(a.parts)} tasks, planned by {a.planned_by}. Your approval is needed."))
    elif a.unplanned:
        found.append(Step(PLAN, "out", a.unplanned))
    elif not mine:
        found.append(Step(PLAN, "out" if a.cancelled else "now", "cancelled" if a.cancelled else ""))
    else:
        found.append(Step(PLAN, "done", f"{len(mine)} task{'s' * (len(mine) != 1)}, planned by {a.planned_by}"))

    written = [t for t in live if t.status in CHECKED or t.status == DONE]
    held = [t for t in live if t.status == HELD]
    busy = [t for t in live if t not in written and t not in held]
    if not mine or not live:
        found.append(Step("work", "out" if a.cancelled or mine else "next", "cancelled" if a.cancelled or mine else ""))
    elif len(written) == len(live):
        found.append(Step("work", "done", "nothing had to be changed" if all(t.reply for t in live) else "written and tested"))
    else:
        who = ", ".join(f"{t.agent} works on {t.id}" if t.status == ACTIVE else f"{t.id} is {STANDS.get(t.status, t.status)}" for t in [*held, *busy][:4])
        found.append(Step("work", "yours" if held and not busy else "now", f"{len(written)} of {len(live)} finished. {who}"))

    real = [t for t in live if not (t.unchanged or t.question)]
    waits = [t for t in real if t.status in CHECKED and not looked_at(s, t)]
    good, bad = [t for t in real if t.verified], [t for t in real if t.unverified]
    if any(dispute(s, t.id) for t in waits):
        t = next(t for t in waits if dispute(s, t.id))
        found.append(Step(VERIFY, "yours", f"{t.id} still has open points. Your decision is needed."))
    elif waits:
        jobs = [(t, job_of(s, VERIFY, t.id)) for t in waits]
        words = ", ".join(f"{j.agent} verifies {t.id}" if j and j.status == ACTIVE else f"{t.id} waits for a verifier" for t, j in jobs)
        found.append(Step(VERIFY, "now", words))
    elif not real and live or not live and mine or a.cancelled:
        found.append(Step(VERIFY, "out", "nothing to verify"))
    elif bad and len(good) + len(bad) == len(real):
        reasons = list(dict.fromkeys(t.unverified for t in bad))
        found.append(Step(VERIFY, "out", (f"{len(good)} of {len(real)} verified. " if good else "") + f"Not verified: {'; '.join(reasons)}"))
    elif real and len(good) == len(real):
        found.append(Step(VERIFY, "done", "verified by " + " and ".join(dict.fromkeys(t.verified for t in good))))
    else:
        merged = bool(real) and all(t.status == DONE for t in real)
        words = [f"{len(good)} of {len(real)} verified"] * bool(good) + ["it was merged before anyone had verified all of it"] * merged
        found.append(Step(VERIFY, "out" if merged else "next", ", ".join(words)))

    judging, extra = job_of(s, JUDGE, a.id), f" {score_of(a).capitalize()}." if a.score else ""
    if dispute(s, a.id):
        found.append(Step(JUDGE, "yours", f"{grade_of(s, a)}. Your decision is needed.{extra}"))
    elif judging:
        found.append(Step(JUDGE, "now", (f"{judging.agent} grades it." if judging.status == ACTIVE else "It waits for a judge.") + extra))
    elif a.grade is not None:
        found.append(Step(JUDGE, "done", f"{grade_of(s, a)}.{extra}"))
    elif a.ungraded or live and not on(s, JUDGE):
        found.append(Step(JUDGE, "out", (a.ungraded or OFF) + ("." if extra else "") + extra))
    elif len(live) == 1:
        found.append(Step(JUDGE, "done" if a.score else "out", "one task needs no judge, because its verifier has seen all of it." + extra))
    elif complete(s, a) and wants_score(s):
        found.append(Step(JUDGE, "now", "measuring the score"))
    else:
        late = "it was merged before a judge had seen it" if live else "nothing to grade"
        found.append(Step(JUDGE, "out" if over(s, a) or a.cancelled else "next", late if over(s, a) or a.cancelled else ""))

    ready = [t for t in live if t.status == IN_REVIEW]
    merged = [t for t in live if t.status == DONE]
    if ready:
        found.append(Step("you", "yours", f"{', '.join(t.id for t in ready)} {'is' if len(ready) == 1 else 'are'} ready for you to merge"))
    elif live and len(merged) == len(live):
        found.append(Step("you", "done", "you have the answer" if all(t.reply for t in live) else "merged"))
    else:
        gone = a.cancelled or bool(mine) and not live
        found.append(Step("you", "out" if gone else "next", f"{len(merged)} of {len(live)} merged" if merged else "cancelled" if gone else ""))

    collected = [m for m in s.mistakes if m[1] == a.id or m[1] in a.tasks]
    if not on(s, LESSONS):
        found.append(Step(LESSONS, "out", OFF))
    elif collected:
        found.append(Step(LESSONS, "next", f"{len(collected)} mistake{'s' * (len(collected) != 1)} to learn from"))
    else:
        found.append(Step(LESSONS, "out" if over(s, a) else "next", "nothing left to learn from" if over(s, a) else ""))
    return found


def open_changes(s: State) -> Task | None:
    """The change with new lessons that waits for you."""
    return next((t for t in s.tasks.values() if t.kind == RULES and t.status not in OVER), None)


def passed_not_shown(s: State, t: Task) -> str:
    """Why finished work is not in front of you yet."""
    a = s.asks.get(t.ask)
    if t.status != PASSED or not a or cleared(s, t):
        return ""
    if dispute(s, t.id) or dispute(s, a.id):
        return "needs your decision"
    if not looked_at(s, t):
        j = job_of(s, VERIFY, t.id)
        return f"{j.agent} verifies it" if j and j.status == ACTIVE else "waits for a verifier"
    if judging := job_of(s, JUDGE, a.id):
        return f"{judging.agent} grades {a.id}" if judging.status == ACTIVE else f"{a.id} waits for a judge"
    left = [o.id for o in tasks(s, a) if o.status not in CHECKED and o.status not in OVER or o.status in CHECKED and not looked_at(s, o)]
    return f"waits for {', '.join(left)} of the same prompt" if left else f"{a.id} is being put together"
