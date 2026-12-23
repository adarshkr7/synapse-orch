"""How hard an agent's model thinks: which levels there are, and which one a task gets. ARCHITECTURE.md, section 6."""

from __future__ import annotations

import re

from synapse.core.settings import value
from synapse.core.state import Agent, State, Task

LEVELS = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")
WORK = "work"
STEPS = ("plan", WORK, "verify", "judge", "lessons")
DEFAULT = "default"  # what you type for: leave it to the CLI


def per_step(text: str) -> dict[str, str]:
    """``verify high, plan xhigh`` as {step: level}. Raises ValueError with the reason."""
    words = re.findall(r"[^\s,;:=]+", text.lower())
    found = dict(zip(words[::2], words[1::2], strict=False))
    if odd := next((w for w in words[::2] if w not in STEPS), ""):
        raise ValueError(f"There is no step called {odd}. Write it like this: verify high, plan xhigh. Steps: {', '.join(STEPS)}.")
    if len(words) % 2:
        raise ValueError(f"Which level for {words[-1]}? Levels: {', '.join(LEVELS)}.")
    if odd := next((w for w in found.values() if w not in LEVELS), ""):
        raise ValueError(f"There is no level called {odd}. Levels: {', '.join(LEVELS)}.")
    return found


def step(s: State, t: Task) -> str:
    """What the settings want for this kind of task, or an empty string."""
    return per_step(value(s.settings, "effort")).get(t.kind or WORK, "")


def nearest(level: str, can: list[str]) -> str:
    """The same level, or the next lower one that this model has, or its lowest."""
    at = LEVELS.index(level)
    lower = [x for x in can if LEVELS.index(x) <= at]
    return max(lower, key=LEVELS.index) if lower else min(can, key=LEVELS.index)


def switchable(a: Agent) -> bool:
    """Synapse can start the CLIs again that it started. OpenCode changes it while it runs."""
    return bool(a.levels) and (a.opened_by_synapse or a.cli == "opencode")


def target(s: State, t: Task, a: Agent) -> str:
    """The level this agent should do this task with. It is the present one if nothing can be changed."""
    if not switchable(a):
        return a.level
    level = step(s, t) or a.effort
    return nearest(level, a.levels) if level else ""


def now(a: Agent) -> str:
    """What the CLI says it uses, or else what it was told."""
    return a.runs or a.level


def waits(a: Agent) -> bool:
    """You chose a level that its CLI has not been told yet."""
    return switchable(a) and a.effort != a.level and not a.closed


def says(a: Agent) -> str:
    """For people, such as "high" or "high, xhigh from its next task". Empty if nobody chose one."""
    if waits(a):
        later = f"{a.effort or 'its CLI’s default'} from its next task"
        return f"{now(a)}, {later}" if now(a) else later
    return now(a) if not a.closed or a.opening else a.effort or a.level
