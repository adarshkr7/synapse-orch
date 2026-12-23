"""Connecting the CLIs on this computer to one project, taking that back, and finding problems.

Only files that git ignores are changed. If the project shares such a file with
others, your own settings for that CLI are used instead. What was added is
remembered, so that exactly that can be removed.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from synapse.agents import link
from synapse.agents.adapters import ADAPTERS, codex, opencode
from synapse.host import git as gitlib
from synapse.host import mac, places
from synapse.host.git import QUIET, Git
from synapse.host.github import GitHub

HERE = Path(__file__).parent
ALL_DAY = 86400  # seconds; an agent waits for work inside a hook
BEGIN, END = "# synapse: begin (added by `synapse connect`, removed by `synapse disconnect`)", "# synapse: end"


def installed() -> list[str]:
    return [cli for cli, adapter in ADAPTERS.items() if adapter.program()]


# ---- the helper that every hook runs ------------------------------------------------------


def _python() -> str:
    """The Python that Synapse's own one is based on. It starts faster, and the helper needs nothing else."""
    base = getattr(sys, "_base_executable", "") or sys.executable
    return base if Path(base).exists() else sys.executable


def _compiler() -> list[str]:
    for name in ("cc", "gcc", "clang", "C:/msys64/ucrt64/bin/gcc.exe", "C:/msys64/mingw64/bin/gcc.exe"):
        if (found := shutil.which(name)) and not mac.only_a_stub(found):
            return [found]
    return []


def helper() -> list[str]:
    """The program and its first arguments. Compiled if this computer can, because it runs before every step."""
    slow = [_python(), "-I", "-S", str(HERE / "helper.py")]
    source, compiler = HERE / "helper.c", _compiler()
    if not compiler or os.environ.get("SYNAPSE_SLOW_HELPER"):
        return slow
    python, script, projects = (str(p).replace("\\", "/") for p in (_python(), HERE / "helper.py", places.home() / "projects"))
    tag = hashlib.sha256(source.read_bytes() + "|".join((python, script, projects)).encode()).hexdigest()[:8]
    target = places.home() / "bin" / f"synapse-hook-{tag}{'.exe' if os.name == 'nt' else ''}"
    if target.exists():
        return [str(target)]
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as work:
        new = Path(work, target.name)
        command = [*compiler, "-O2", *([] if mac.MAC else ["-s"]), f'-DPYTHON="{python}"', f'-DHELPER="{script}"', f'-DPROJECTS="{projects}"', str(source), "-o", str(new)]
        env = {**os.environ, "PATH": os.path.dirname(compiler[0]) + os.pathsep + os.environ.get("PATH", "")}
        try:
            built = subprocess.run([*command, *(["-lws2_32"] if os.name == "nt" else [])], capture_output=True, env=env, timeout=60, **QUIET)
            other = b'{"session_id":"nobody"}'
            works = built.returncode == 0 and subprocess.run([str(new), work, "claude", "Stop"], input=other, capture_output=True, timeout=10, **QUIET)
            if not works or works.returncode or works.stdout:
                return slow
            os.replace(new, target)
        except (OSError, subprocess.SubprocessError):
            return slow
    return [str(target)]


def in_shell(data: Path, cli: str, event: str) -> str:
    """The same as one line, for CLIs that give it to a shell.

    On Windows that is cmd, called in a way that breaks quotation marks. So the
    program's path is escaped without them, and the project is named by its key.
    """
    program = helper()
    if os.name != "nt":
        return shlex.join([*program, str(data), cli, event])
    if len(program) > 1:
        script = places.home() / "bin" / "synapse-hook.cmd"
        script.parent.mkdir(parents=True, exist_ok=True)
        home = str(Path.home())
        line = " ".join(f'"{p}"' if "\\" in p else p for p in program).replace("%", "%%").replace(home, "%USERPROFILE%")
        script.write_text(f'@{line} "%~dp0..\\projects\\%~1" %2 %3\n', encoding="oem", errors="replace")
        program = [str(script)]
    return " ".join([re.sub(r"([ ^&(),;=!'])", r"^\1", program[0]), data.name, cli, event])


def _listed() -> dict[str, dict[str, bool]]:
    """For Antigravity. Otherwise its model does not see that they exist."""
    return {t["name"]: {"eager": True} for t in link.TOOLS}


def _link(data: Path) -> list[str]:
    return [sys.executable, "-I", "-m", "synapse.agents.link", str(data)]  # -I: a file in the project must not replace a part of Python


# ---- changing settings files -----------------------------------------------------------------


class Connector:
    def __init__(self, root: Path, data: Path) -> None:
        self.root, self.data = root, data
        self.git = Git(root)
        self._path = data / "connected.json"
        self.done: dict[str, Any] = json.loads(self._path.read_text(encoding="utf-8")) if self._path.exists() else {}

    @property
    def connected(self) -> list[str]:
        return [cli for cli in ADAPTERS if cli in self.done]

    def _remember(self) -> None:
        self._path.write_text(json.dumps(self.done, indent=1), encoding="utf-8")

    def _tracked(self, name: str) -> bool:
        return self.git.try_("ls-files", "--error-unmatch", name)[0]

    def _file(self, name: str, own: Path) -> Path:
        """The project's file, or your own one if the project's is shared with others."""
        if self._tracked(name):
            return own
        path = self.root / name
        if not self.git.try_("check-ignore", "-q", name)[0]:
            exclude = Path(self.git("rev-parse", "--path-format=absolute", "--git-path", "info/exclude"))
            exclude.parent.mkdir(parents=True, exist_ok=True)
            text = exclude.read_text(encoding="utf-8", errors="replace") if exclude.exists() else ""
            exclude.write_text(f"{text.rstrip()}\n/{name}\n".lstrip("\n"), encoding="utf-8", newline="\n")
            self.done.setdefault("ignored", []).append(f"/{name}")
        return path

    @staticmethod
    def _load(path: Path) -> dict[str, Any]:
        if not path.exists() or not path.read_text(encoding="utf-8-sig").strip():
            return {}
        try:
            found = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(found, dict):
                return found
        except ValueError:
            pass
        raise ValueError(f"{path} is not valid JSON, so Synapse leaves it alone. Repair it and run synapse connect again.")

    @staticmethod
    def _store(path: Path, content: dict[str, Any] | str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        new = path.with_name(path.name + ".synapse-new")
        new.write_text(content if isinstance(content, str) else json.dumps(content, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
        os.replace(new, path)

    def _hook(self, cli: str, event: str, **more: Any) -> dict[str, Any]:
        if cli == "claude":  # it can start a program directly, without a shell
            program, *args = [*helper(), str(self.data), cli, event]
            return {"type": "command", "command": program, "args": args, "timeout": ALL_DAY, **more}
        return {"type": "command", "command": in_shell(self.data, cli, event), "timeout": ALL_DAY, **more}

    def _is_ours(self, entry: Any) -> bool:
        return self.data.name in json.dumps(entry)

    def connect(self, clis: list[str]) -> list[str]:
        """Returns what you should know, one line each."""
        said = []
        for cli in clis:
            self.disconnect([cli])
            try:
                getattr(self, "_connect_" + cli)()
                said.append(f"{ADAPTERS[cli].NAME} is connected. {self._next(cli)}")
            except (OSError, ValueError, gitlib.GitError) as error:
                said.append(f"{ADAPTERS[cli].NAME} could not be connected: {error}")
            self._remember()
        return said

    @staticmethod
    def _next(cli: str) -> str:
        if cli == "opencode":
            return "Open sessions notice it by themselves."
        if cli == "codex":
            return "The next time it starts here it may ask you to trust this folder and Synapse's hooks. It ignores Synapse until you do."
        return "The next time it starts here it may ask whether you trust this folder."

    def _connect_claude(self) -> None:
        path = self._file(".claude/settings.local.json", Path.home() / ".claude" / "settings.json")
        content, new = self._load(path), not path.exists()
        for event in ADAPTERS["claude"].EVENTS:
            entry: dict[str, Any] = {"hooks": [self._hook("claude", event, **({"onFailure": "block"} if event == "PreToolUse" else {}))]}
            if "Tool" in event or event == "PermissionRequest":
                entry["matcher"] = "*"
            if event in ("UserPromptSubmit", "SessionStart", "SessionEnd", "PostToolUse", "PostToolUseFailure"):
                entry["hooks"][0]["timeout"] = 30
            content.setdefault("hooks", {}).setdefault(event, []).append(entry)
        allow = content.setdefault("permissions", {}).setdefault("allow", [])
        added = "mcp__synapse" not in allow
        if added:
            allow.append("mcp__synapse")
        self._store(path, content)
        self.done["claude"] = {"file": str(path), "new": new, "allow": added}
        self._claude("mcp", "add", "synapse", "-s", "local", "--", *_link(self.data))

    def _claude(self, *args: str, check: bool = True) -> None:
        done = subprocess.run([*ADAPTERS["claude"].program(), *args], cwd=self.root, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, **QUIET)
        if check and done.returncode:
            raise ValueError(f"claude {' '.join(args[:2])}: {(done.stderr or done.stdout).strip()[-300:]}")

    def _connect_codex(self) -> None:
        hooks = self._file(".codex/hooks.json", codex.home() / "hooks.json")
        config = self._file(".codex/config.toml", codex.home() / "config.toml")
        content, new = self._load(hooks), not hooks.exists()
        for event in ADAPTERS["codex"].EVENTS:
            entry = {"hooks": [self._hook("codex", event)]}
            if event in ("SessionStart", "SessionEnd", "UserPromptSubmit"):
                entry["hooks"][0]["timeout"] = 30 if event != "SessionEnd" else 3
            content.setdefault("hooks", {}).setdefault(event, []).append(entry)
        text = config.read_text(encoding="utf-8") if config.exists() else ""
        if re.search(r"^\s*\[mcp_servers\.synapse\]", text, re.M):
            raise ValueError(f"{config} already has tools called synapse.")
        program, *args = _link(self.data)
        block = [BEGIN, "[mcp_servers.synapse]", f"command = {json.dumps(program)}", f"args = {json.dumps(args)}", 'default_tools_approval_mode = "approve"', END]
        self.done["codex"] = {"file": str(hooks), "new": new, "config": str(config), "config_new": not config.exists()}
        self._store(hooks, content)
        self._store(config, text.rstrip("\n") + ("\n\n" if text.strip() else "") + "\n".join(block) + "\n")

    def _connect_antigravity(self) -> None:
        user = Path.home() / ".gemini" / "config"
        hooks = self._file(".agents/hooks.json", user / "hooks.json")
        tools = self._file(".agents/mcp_config.json", user / "mcp_config.json")
        content, new = self._load(hooks), not hooks.exists()
        entry: dict[str, Any] = {}
        for event in ADAPTERS["antigravity"].EVENTS:
            one = [self._hook("antigravity", event)]
            entry[event] = [{"matcher": "*", "hooks": one}] if "Tool" in event else one
        content[f"synapse-{self.data.name}"] = entry
        servers, tools_new = self._load(tools), not tools.exists()
        if "synapse" in servers.get("mcpServers", {}):
            raise ValueError(f"{tools} already has tools called synapse.")
        program, *args = _link(self.data)
        servers.setdefault("mcpServers", {})["synapse"] = {"command": program, "args": args, "tools": _listed()}
        self.done["antigravity"] = {"file": str(hooks), "new": new, "tools": str(tools), "tools_new": tools_new}
        self._store(hooks, content)
        self._store(tools, servers)

    def _plugin(self) -> str:
        setup = {"data": str(self.data), "tools": link.TOOLS}
        return (HERE / "opencode.js").read_text(encoding="utf-8").replace('JSON.parse("@@SETUP@@")', json.dumps(setup, indent=2, ensure_ascii=False))

    def _connect_opencode(self) -> None:
        if old := opencode.too_old():
            raise ValueError(old)
        name = ".opencode/plugins/synapse.js"
        if self._tracked(name):
            raise ValueError(f"{name} is in git, but it belongs to one computer. Take it out: git rm --cached {name}")
        path = self._file(name, self.root / name)
        self.done["opencode"] = {"file": str(path)}
        self._store(path, self._plugin())

    def refresh(self) -> None:
        """After an update of Synapse: the plugin and Antigravity's list of tools are copies, so they have to be written again."""
        path = Path(self.done.get("opencode", {}).get("file", ""))
        if path.is_file() and path.read_text(encoding="utf-8") != (new := self._plugin()):
            self._store(path, new)
        path = Path(self.done.get("antigravity", {}).get("tools", ""))
        if path.is_file() and (ours := (content := self._load(path)).get("mcpServers", {}).get("synapse")) and ours.get("tools") != _listed():
            ours["tools"] = _listed()
            self._store(path, content)

    def disconnect(self, clis: list[str] | None = None) -> list[str]:
        """Remove exactly what was added. A file that Synapse created, and that holds nothing else, goes too."""
        gone = []
        for cli in clis or list(ADAPTERS):
            if done := self.done.get(cli):
                getattr(self, "_disconnect_" + cli)(done)
                del self.done[cli]  # only now, so that a problem in between does not make Synapse forget what it added
                gone.append(ADAPTERS[cli].NAME)
        if not self.connected and (lines := set(self.done.pop("ignored", []))):
            exclude = Path(self.git("rev-parse", "--path-format=absolute", "--git-path", "info/exclude"))
            kept = [x for x in exclude.read_text(encoding="utf-8", errors="replace").splitlines() if x not in lines]
            exclude.write_text("\n".join(kept) + "\n" if kept else "", encoding="utf-8", newline="\n")
        self._remember()
        return gone

    def _finish(self, path: Path, content: dict[str, Any] | str, created: bool) -> None:
        if created and not content:
            path.unlink(missing_ok=True)
            for folder in path.parents:
                if self.root not in folder.parents or not folder.exists() or any(folder.iterdir()):
                    break
                try:
                    folder.rmdir()
                except OSError:
                    break  # a session that is open right now is using it; an empty folder does no harm
        elif path.exists():
            self._store(path, content)

    def _without_hooks(self, content: dict[str, Any]) -> dict[str, Any]:
        hooks = {event: [e for e in entries if not self._is_ours(e)] for event, entries in content.pop("hooks", {}).items()}
        if hooks := {event: entries for event, entries in hooks.items() if entries}:
            content["hooks"] = hooks
        return content

    def _disconnect_claude(self, done: dict[str, Any]) -> None:
        path = Path(done["file"])
        content = self._without_hooks(self._load(path))
        if done["allow"] and "mcp__synapse" in (allowed := content.get("permissions", {}).get("allow", [])):
            allowed.remove("mcp__synapse")
            if not allowed:
                del content["permissions"]["allow"]
            if not content["permissions"]:
                del content["permissions"]
        self._finish(path, content, done["new"])
        self._claude("mcp", "remove", "synapse", "-s", "local", check=False)

    def _disconnect_codex(self, done: dict[str, Any]) -> None:
        self._finish(Path(done["file"]), self._without_hooks(self._load(Path(done["file"]))), done["new"])
        config = Path(done["config"])
        if config.exists():
            text = re.sub(rf"\n*{re.escape(BEGIN)}.*?{re.escape(END)}\n?", "\n", config.read_text(encoding="utf-8"), flags=re.S)
            self._finish(config, text if text.strip() else "", done["config_new"])

    def _disconnect_antigravity(self, done: dict[str, Any]) -> None:
        content = self._load(Path(done["file"]))
        content.pop(f"synapse-{self.data.name}", None)
        self._finish(Path(done["file"]), content, done["new"])
        servers = self._load(Path(done["tools"]))
        servers.get("mcpServers", {}).pop("synapse", None)
        if not servers.get("mcpServers", True):
            del servers["mcpServers"]
        self._finish(Path(done["tools"]), servers, done["tools_new"])

    def _disconnect_opencode(self, done: dict[str, Any]) -> None:
        self._finish(Path(done["file"]), {}, True)


# ---- finding problems --------------------------------------------------------------------------


def doctor(root: Path, data: Path, settings: dict[str, str]) -> list[tuple[bool, str]]:
    """(fine, what was found and what to do about it)"""
    found: list[tuple[bool, str]] = []
    version = gitlib.version()
    if version < gitlib.NEEDED:
        return [(False, f"git {'.'.join(map(str, version)) or 'is missing'}. Synapse needs {'.'.join(map(str, gitlib.NEEDED))} or newer: {'xcode-select --install, or brew install git' if mac.MAC else 'https://git-scm.com'}")]
    found.append((True, f"git {'.'.join(map(str, version))}"))
    if not (root / ".git").exists():
        return [*found, (False, f"{root} has no git repository. Run: synapse")]
    git, connector = Git(root), Connector(root, data)
    if not git.commit_of("HEAD"):
        found.append((False, "This repository has no commit yet. Agents need one to start from: git add -A && git commit -m \"First version\""))
    for cli, adapter in ADAPTERS.items():
        if not (program := adapter.program()):
            found.append((True, f"{adapter.NAME} is not installed"))
            continue
        try:
            out = subprocess.run([*program, "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, **QUIET).stdout.strip().splitlines()
        except (OSError, subprocess.SubprocessError) as error:
            found.append((False, f"{adapter.NAME} does not start: {error}"))
            continue
        if cli == "opencode" and (old := opencode.too_old()):
            found.append((False, f"{adapter.NAME}: {old}"))
            continue
        ok = cli in connector.connected
        found.append((ok, f"{adapter.NAME} {out[0] if out else ''}: {'connected' if ok else 'not connected to this project. Run: synapse connect'}"))
        if ok and not Path(connector.done[cli]["file"]).exists():
            found.append((False, f"{connector.done[cli]['file']} is gone. Run: synapse connect"))
    hub, problem = GitHub.find(git)
    if hub:
        branch = git.main_name(True)
        found.append((True, f"GitHub: {hub.repo}"))
        protected = hub.protected(branch)
        if protected is False:
            found.append((False, f"{branch} is not protected on GitHub, so anything with your login could push to it directly. Protect it in the repository's settings, under Branches."))
    else:
        found.append((not problem, problem or "No GitHub repository. Finished work stays on this computer as branches, see /pr."))
    found.append((bool(settings.get("test")), f"Tests: {settings['test']}" if settings.get("test") else "No test command is set. Set one in Synapse: /config test …"))
    if len(helper()) > 1:
        found.append((True, "No C compiler was found, so Synapse's check before each step takes about a tenth of a second"))
    return found
