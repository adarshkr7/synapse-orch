"""Write locks on single files: who may write what, and who waits for whom.

Reads need no locks. Every agent works in its own folder, so a reader always
sees a stable copy. Only writers can clash.
"""

from __future__ import annotations

from collections.abc import Iterable

from synapse.core import paths
from synapse.core.state import State


def holder(state: State, path: str, agent: str) -> str | None:
    """The other agent that holds ``path``, or None."""
    lock = state.locks.get(paths.key(path))
    return lock.agent if lock and lock.agent != agent else None


def holds(state: State, path: str, agent: str) -> bool:
    lock = state.locks.get(paths.key(path))
    return bool(lock and lock.agent == agent)


def blockers(state: State, agent: str, wanted: Iterable[str], before: int | None = None) -> dict[str, str]:
    """path -> the agent to wait for: the current holder, or someone who asked earlier.

    Counting earlier requests keeps it first come, first served, so a request
    for many files cannot be starved by a stream of small ones.
    """
    found: dict[str, str] = {}
    earlier = [
        (claim.seq, claim.agent, {paths.key(p) for p in claim.paths})
        for claim in state.claims.values()
        if claim.agent != agent and (before is None or claim.seq < before)
    ]
    earlier.sort()
    for path in wanted:
        other = holder(state, path, agent)
        if other is None and not holds(state, path, agent):
            other = next((a for _, a, keys in earlier if paths.key(path) in keys), None)
        if other:
            found[path] = other
    return found


def wait_graph(state: State) -> dict[str, set[str]]:
    return {c.agent: set(blockers(state, c.agent, c.paths, c.seq).values()) for c in state.claims.values()}


def find_circle(graph: dict[str, set[str]]) -> list[str]:
    """Agents that all wait for each other, or an empty list."""
    finished: set[str] = set()
    for start in sorted(graph):
        path: list[str] = []
        position: dict[str, int] = {}
        stack = [(start, iter(sorted(graph.get(start, ()))))] if start not in finished else []
        if stack:
            position[start] = 0
            path.append(start)
        while stack:
            node, edges = stack[-1]
            for nxt in edges:
                if nxt in position:
                    return path[position[nxt] :]
                if nxt not in finished:
                    position[nxt] = len(path)
                    path.append(nxt)
                    stack.append((nxt, iter(sorted(graph.get(nxt, ())))))
                    break
            else:
                stack.pop()
                finished.add(node)
                path.pop()
                del position[node]
    return []
