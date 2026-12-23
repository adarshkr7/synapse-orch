"""Passes one hook call from a CLI to Synapse and prints the answer.

Usage: helper.py DATA_FOLDER CLI EVENT

It runs before every tool call of a joined session, so it imports almost
nothing and knows nothing about the CLIs. If Synapse has crashed, it starts it
again. If even that fails, a tool call is refused rather than let through.
"""

import os
import socket
import sys
import time

LONGEST_START = float(os.environ.get("SYNAPSE_WAIT", "20"))  # seconds


def ask(data, cli, event, text):
    """The answer, or None if Synapse is not there."""
    import json

    try:
        with open(os.path.join(data, "address.json"), encoding="utf-8") as file:
            where = json.load(file)
        with socket.create_connection(("127.0.0.1", where["port"]), 5) as link:
            link.settimeout(None)  # at the end of a turn, the answer may take hours
            link.sendall(f"hook {where['secret']} {cli} {event} {os.getpid()} {len(text)}\n".encode() + text)
            parts = []
            while part := link.recv(65536):
                parts.append(part)
        size, _, answer = b"".join(parts).partition(b"\n")
        return answer if size and int(size) == len(answer) else None
    except (OSError, ValueError, KeyError):
        return None


def start(data):
    """Start Synapse again after a crash. Two at once do no harm: the second one ends by itself."""
    import json
    import subprocess

    try:
        with open(os.path.join(data, "start.json"), encoding="utf-8") as file:
            how = json.load(file)
        options = {"creationflags": 0x08000000 | 0x00000200} if os.name == "nt" else {"start_new_session": True}
        with open(os.path.join(data, "service.log"), "ab") as log:
            subprocess.Popen(how["command"], cwd=how["cwd"], stdin=subprocess.DEVNULL, stdout=log, stderr=log, **options)
    except (OSError, ValueError, KeyError):
        pass


def session_of(text):
    import json

    try:
        found = json.loads(text)
        return str(found.get("session_id") or found.get("conversationId") or "")
    except (ValueError, AttributeError):
        return ""


def refuse(cli, event):
    """Synapse cannot be reached at all."""
    if event != "PreToolUse":
        return b""
    why = "Synapse is not answering, so nothing may be changed. End your turn and tell the user to run synapse."
    if cli == "antigravity":
        return ('{"decision":"deny","reason":"%s"}' % why).encode()
    return ('{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"%s"}}' % why).encode()


def main():
    data, cli, event = sys.argv[1:4]
    text = sys.stdin.buffer.read()
    session = session_of(text)
    joined = session.replace("-", "").replace("_", "").replace(".", "").isalnum() and os.path.exists(os.path.join(data, "sessions", session))
    if not joined and b"ynapse" not in text and event != "SessionStart":
        return  # after /clear, a window that joined has a new session, which only Synapse can recognise
    answer = ask(data, cli, event, text)
    until = time.monotonic() + LONGEST_START
    if answer is None and joined:
        start(data)
    while answer is None and joined and time.monotonic() < until and os.path.exists(os.path.join(data, "sessions", session)):
        time.sleep(0.25)
        began = time.monotonic()
        answer = ask(data, cli, event, text)
        until += time.monotonic() - began  # it answered for a while, so this is a new crash
        if answer is None and time.monotonic() - began > 5:
            start(data)
    if answer is None and joined:
        answer = refuse(cli, event)
    if answer:
        sys.stdout.buffer.write(answer)
        sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
