from types import ModuleType

from synapse.agents.adapters import antigravity, claude, codex, opencode

ADAPTERS: dict[str, ModuleType] = {"claude": claude, "codex": codex, "antigravity": antigravity, "opencode": opencode}
NAMES = {"agy": "antigravity", "gemini": "antigravity", "oc": "opencode"}
ALL = ", ".join(a.NAME for a in list(ADAPTERS.values())[:-1]) + " and " + list(ADAPTERS.values())[-1].NAME
