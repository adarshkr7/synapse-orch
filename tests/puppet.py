"""A session without any AI that uses Synapse exactly as a real CLI does: the real helper for every
hook, in that CLI's own format, and the real tools through their own process.

Run as a program, it is a stand-in for the CLI itself: it joins, and does every task it gets.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import pytest

from synapse.agents.connect import Connector, helper

NODE_CRASH = 0xC0000409  # node 24.15 on Windows, about once in 500 local connections; OpenCode itself does not use node
QUIET = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


class Denied(Exception):
    pass


class Puppet:
    def __init__(self, root, data, cli="claude", session=None, prompt="synapse join"):
        self.root, self.data, self.cli = Path(root), Path(data), cli
        self.session = session or str(uuid.uuid4())
        self.waiting, self.text, self.link, self.count = None, "", None, 0
        self.said = self.prompt(prompt)
        found = re.search(r"Synapse as ([\w-]+-\d{4})", self.said)
        self.code = found[1] if found else ""

    @property
    def copy(self):
        return self.root / ".synapse" / "local" / "worktrees" / self.code

    # ---- hooks, in each CLI's own words ------------------------------------------------

    def hook(self, event, **raw):
        if self.cli == "antigravity":
            raw = {"conversationId": self.session, "workspacePaths": [str(self.root)], "modelName": "gemini-4", "lastUserInput": getattr(self, "typed", ""), "cwd": str(self.root), **raw}
        else:
            raw = {"session_id": self.session, "cwd": str(self.root), "hook_event_name": event, **raw}
            raw |= {"model": "gpt-5.5"} if self.cli == "codex" else {}
        done = subprocess.run([*helper(), str(self.data), self.cli, event], input=json.dumps(raw, indent=1).encode(), capture_output=True, cwd=self.root, **QUIET)
        assert done.returncode == 0, done.stderr.decode()
        return json.loads(done.stdout) if done.stdout.strip() else {}

    def prompt(self, text):
        self.typed = text
        if self.cli == "antigravity":
            steps = self.hook("PreInvocation", invocationNum=0)["injectSteps"]
            return steps[0]["systemMessage"]["systemMessage"] if steps else ""
        return self.hook("UserPromptSubmit", prompt=text).get("hookSpecificOutput", {}).get("additionalContext", "")

    def _before(self, name, args):
        if self.cli == "antigravity":
            out = self.hook("PreToolUse", toolCall={"id": "1", "name": name, "args": args})
            if out.get("decision") == "deny":
                raise Denied(out["reason"])
            assert out == {}, "a plain yes must not switch off the CLI's own questions"
            return
        out = self.hook("PreToolUse", tool_name=name, tool_input=args).get("hookSpecificOutput", {})
        if out.get("permissionDecision") == "deny":
            raise Denied(out["permissionDecisionReason"])
        assert not out

    def _after(self, name, args, error=""):
        if self.cli == "antigravity":
            self.hook("PostToolUse", toolCall={"id": "1", "name": name, "args": args}, **({"error": error} if error else {}))
            self.count += 1
            steps = self.hook("PreInvocation", invocationNum=self.count)["injectSteps"]
            return steps[0]["systemMessage"]["systemMessage"] if steps else ""
        event = "PostToolUseFailure" if error and self.cli == "claude" else "PostToolUse"
        more = {"error": error} if event == "PostToolUseFailure" else {"tool_response": f"Exit code: {1 if error else 0}\n{error}"}
        return self.hook(event, tool_name=name, tool_input=args, **more).get("hookSpecificOutput", {}).get("additionalContext", "")

    def read(self, path):
        full = self.copy / path
        self._before(*{
            "claude": ("Read", {"file_path": str(full)}), "antigravity": ("read_file", {"Path": str(full)}),
            "codex": ("Bash", {"command": f'cd "{self.copy.as_posix()}" && cat {path}'}),
        }[self.cli])  # fmt: skip
        return full.read_text(encoding="utf-8")

    def _edit(self, full, text):
        return {
            "claude": ("Write", {"file_path": str(full), "content": text if isinstance(text, str) else ""}),
            "codex": ("apply_patch", {"command": f"*** Begin Patch\n*** Update File: {full}\n@@\n*** End Patch"}),
            "antigravity": ("write_file", {"Path": str(full)}),
        }[self.cli]

    def write(self, path, text):
        """One edit, as the CLI would do it: ask, change the file, say so."""
        full = Path(path) if os.path.isabs(path) else self.copy / path
        name, args = self._edit(full, text)
        self._before(name, args)
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_text(text(full.read_text(encoding="utf-8")) if callable(text) else text, encoding="utf-8", newline="\n")
        return self._after(name, args)

    def put(self, path, text):
        """Like ``write``, and reads the file again when told to."""
        for _ in range(3):
            try:
                return self.write(path, text)
            except Denied as error:
                if "since you last read it" not in str(error):
                    raise
        raise AssertionError("still told to read it again")

    def run(self, command, error=""):
        name, args = ("run_command", {"CommandLine": command}) if self.cli == "antigravity" else ("Bash", {"command": command})
        self._before(name, args)
        return self._after(name, args, error)

    # ---- the end of a turn, and tasks ------------------------------------------------------

    def end(self):
        """The turn ends. The hook holds the session until there is something to do."""
        got = []
        thread = threading.Thread(target=lambda: got.append(self.hook("Stop", **({"terminationReason": "NO_TOOL_CALL"} if self.cli == "antigravity" else {}))), daemon=True)
        thread.start()
        self.waiting = thread, got

    def hear(self, limit=40):
        """What wakes it up."""
        if not self.waiting:
            self.end()
        (thread, got), self.waiting = self.waiting, None
        thread.join(limit)
        assert not thread.is_alive(), f"{self.code} heard nothing"
        out = got[0]
        self.count = 0
        if self.cli == "antigravity" and out.get("decision") == "continue":
            self.hook("PreInvocation", invocationNum=0)
        self.text = out.get("reason", "") if out.get("decision") in ("block", "continue") else ""
        return self.text

    def take(self, files=(), limit=40):
        """Wait for a task and accept it."""
        text = self.hear(limit)
        found = re.search(r"accept tool with code (\w+)", text)
        assert found, f"not a task: {text!r}"
        self.text += "\n" + self.use("accept", code=found[1], files=list(files), done_when="it works")
        return self.text

    def use(self, name, /, **args):
        """One of the tools that Synapse gives to agents. Returns its text; problems come back as text too."""
        if not self.link:
            command = [sys.executable, "-I", "-m", "synapse.agents.link", str(self.data)]
            self.link = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=self.root, **QUIET)
            assert self._ask("initialize", protocolVersion="2025-06-18")["serverInfo"]["name"] == "synapse"
            assert name in {t["name"] for t in self._ask("tools/list")["tools"]}
        reply = self._ask("tools/call", name=name, arguments=args)
        self.failed = reply["isError"]
        return reply["content"][0]["text"]

    def _ask(self, method, **params):
        self.link.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode() + b"\n")
        self.link.stdin.flush()
        return json.loads(self.link.stdout.readline())["result"]

    def finish(self, summary="done"):
        text = self.use("finish", summary=summary)
        self.end()
        return text

    def close(self):
        if self.link:
            self.link.kill()
            self.link.wait()
            self.link.stdin.close()
            self.link.stdout.close()


class OpenCode(Puppet):
    """The same for OpenCode: its stand-in is opencode.mjs, in which Synapse's real plugin runs."""

    def __init__(self, root, data, cli="opencode", session=None, prompt="synapse join"):
        session = session or f"ses_{uuid.uuid4().hex[:20]}"
        plugin = Path(root, ".opencode/plugins/synapse.js")
        if not plugin.exists():
            plugin = Path(data, "plugin.mjs")
            plugin.write_text(Connector(Path(root), Path(data))._plugin(), encoding="utf-8")
        command = [shutil.which("node"), str(Path(__file__).with_name("opencode.mjs")), str(plugin), str(root), session]
        self.host = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=root, **QUIET)
        self.say("load")
        super().__init__(root, data, "opencode", session, prompt)

    def say(self, name, /, **args):
        self.tell(name, **args)
        return self.answer()

    def tell(self, name, /, **args):
        self.host.stdin.write(json.dumps({"do": name, **args}).encode() + b"\n")
        self.host.stdin.flush()

    def answer(self):
        line = self.host.stdout.readline()
        if not line and self.host.wait(10) == NODE_CRASH:
            pytest.skip("node itself crashed, as it also does without Synapse")
        found = json.loads(line)
        assert "broken" not in found, found["broken"]
        return found

    def prompt(self, text):
        found = self.say("prompt", text=text)
        assert found["prompt"] == text, "what you typed stays as it is"
        self.model = found["model"]
        return found["text"]

    def _before(self, name, args, **more):
        if no := self.say("before", tool=name, input=args, **more).get("no"):
            raise Denied(no)

    def _after(self, name, args, error=""):
        failed = {"exit": 1, "output": error} if error and name == "shell" else {"error": error} if error else {}
        return self.say("after", tool=name, input=args, **failed)["text"]

    def _edit(self, full, text):
        return "write", {"path": str(full), "content": text if isinstance(text, str) else ""}

    def read(self, path):
        full = self.copy / path
        self._before("read", {"path": str(full)})
        return full.read_text(encoding="utf-8")

    def run(self, command, error=""):
        self._before("shell", {"command": command})
        return self._after("shell", {"command": command}, error)

    def end(self):
        self.say("end")
        self.tell("hear")
        self.waiting = True

    def hear(self, limit=40):
        if not self.waiting:
            self.end()
        got = []
        thread = threading.Thread(target=lambda: got.append(self.answer()), daemon=True)
        thread.start()
        thread.join(limit)
        assert got, f"{self.code} heard nothing"
        self.waiting, self.text, self.headings, self.said_model = None, got[0]["text"], got[0]["headings"], got[0]["model"]
        return self.text

    def use(self, name, /, **args):
        found = self.say("use", name=name, input=args)
        self.failed = found["failed"]
        return found["text"]

    def close(self):
        self.host.kill()
        self.host.wait()
        self.host.stdin.close()
        self.host.stdout.close()


def after(flag):
    return sys.argv[sys.argv.index(flag) + 1] if flag in sys.argv else None


def main():
    """``puppet.py [--resume SESSION] PROMPT``, opened by Synapse as if it were Claude Code, or the same for OpenCode."""
    from synapse.host import places

    if sys.argv[1:] == ["--version"]:
        print("9.9.9")
        return
    if sys.argv[1:] == ["models"]:
        print("opencode/big-pickle\nanthropic/claude-sonnet-5-5\nopenrouter/claude-sonnet-5-5\nanthropic/claude-haiku-5-5")
        return
    if sys.argv[1:] == ["--standalone", "api", "GET", "/api/model"]:
        print(json.dumps({"data": [{"providerID": "opencode", "id": "big-pickle", "variants": [{"id": "high"}, {"id": "low"}]}, {"providerID": "anthropic", "id": "claude-haiku-5-5"}]}))
        return
    if sys.argv[1:2] == ["mcp"]:  # connecting it
        with open(places.home() / "mcp.txt", "a", encoding="utf-8") as file:
            file.write(json.dumps(sys.argv[2:]) + "\n")
        return
    root = Path.cwd()
    data = places.data_folder(root)
    if "--standalone" in sys.argv:
        me = OpenCode(root, data, session=after("--session"), prompt=after("--prompt"))
    elif "--log-file" in sys.argv:  # Antigravity on Windows, which hears its first prompt only after a while
        log = open(after("--log-file"), "w", encoding="utf-8")  # noqa: SIM115  (it stays open, as in the real one)
        for line in ("loaded 1 named hooks from 1 hooks.json file(s)", "", "Experiments refreshed after login", "loaded 1 named hooks from 1 hooks.json file(s)"):
            print(line, file=log, flush=True)
            time.sleep(0.4)
        me = Puppet(root, data, "antigravity", after("--conversation"), input("> "))
    else:
        me = Puppet(root, data, "claude", after("--resume"), sys.argv[-1])
    while text := me.hear(86400):
        found = re.search(r"accept tool with code (\w+)", text)
        if found:
            me.use("accept", code=found[1], files=[], done_when="it works")
            name = re.search(r"\S+\.txt", text)
            me.put(name[0] if name else "made.txt", f"by {me.code}\n")
            me.use("finish", summary="made it")


if __name__ == "__main__":
    main()
