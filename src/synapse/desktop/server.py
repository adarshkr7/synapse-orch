"""Serves the page and its calls on this computer, to the app's own window only.

Every address starts with a random token. A website in your browser, or a program
of another user, does not know it. ``Host``, ``Origin`` and ``Sec-Fetch-Site`` are
checked as well, so that a known address alone would not be enough for a website.
"""

from __future__ import annotations

import json
import queue
import secrets
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from typing import Any

from synapse.core.kernel import Refused
from synapse.desktop.app import App, BadCall
from synapse.host.wire import NotRunning

CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; font-src 'self'; connect-src 'self'; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'; require-trusted-types-for 'script'; trusted-types 'none'"
)
HEADERS = {
    "Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin", "Cross-Origin-Opener-Policy": "same-origin", "Cache-Control": "no-store",
}  # fmt: skip
KINDS = {"html": "text/html", "css": "text/css", "js": "text/javascript", "png": "image/png", "svg": "image/svg+xml", "woff2": "font/woff2"}
LONGEST = 1024 * 1024  # of one call
BEHIND = 300  # a page that is this many messages behind gets a fresh start instead


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, app: App) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.app, self.token = app, secrets.token_urlsafe(32)
        page = files("synapse.desktop").joinpath("page")
        self.pages = {f"{folder}{f.name}": f.read_bytes() for folder, where in (("", page), ("fonts/", page.joinpath("fonts"))) for f in where.iterdir() if f.is_file()}
        self.host = f"127.0.0.1:{self.server_address[1]}"
        self.home = f"http://{self.host}/{self.token}/"

    def begin(self) -> None:
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.2}, name="synapse-page", daemon=True).start()

    def handle_error(self, request: Any, client_address: Any) -> None:
        pass  # the window was closed or reloaded while an answer was on its way


class Handler(BaseHTTPRequestHandler):
    server: Server
    protocol_version = "HTTP/1.1"
    timeout = 60

    def version_string(self) -> str:
        return "Synapse"

    def log_message(self, format: str, *args: Any) -> None:
        pass  # addresses contain the token

    def _allowed(self) -> str | None:
        """The path below the token, or None for anyone who should not be here."""
        _, token, *rest = self.path.split("?", 1)[0].split("/", 2) + [""]
        if self.headers.get("Host") != self.server.host or not secrets.compare_digest(token.encode(), self.server.token.encode()):
            return None
        if self.headers.get("Origin") not in (None, f"http://{self.server.host}"):  # browsers leave it out when they only read
            return None
        if self.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none"):
            return None
        return rest[0]

    def _send(self, status: int, body: bytes = b"", kind: str = "text/plain") -> None:
        self.send_response(status)
        for name, value in HEADERS.items():
            self.send_header(name, value)
        self.send_header("Content-Type", f"{kind}; charset=utf-8" if kind.startswith("text/") or kind.endswith("json") else kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _refuse(self, status: int = 404) -> None:
        """Answer and hang up. What was still being sent is read and dropped: otherwise Windows breaks the connection, and the answer is lost."""
        self.close_connection = True
        self._send(status)
        try:
            self.connection.shutdown(socket.SHUT_WR)
            self.connection.settimeout(0.5)
            for _ in range(LONGEST // 65536):
                if not self.connection.recv(65536):
                    break
        except OSError:
            pass  # already gone, or silent for too long

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        self._refuse(code)  # for what the base class refuses itself, such as other methods

    def do_GET(self) -> None:
        name = self._allowed()
        if name is None:
            return self._refuse()
        if name == "stream":
            return self._stream()
        body = self.server.pages.get(name or "index.html")
        kind = KINDS.get((name or "index.html").rpartition(".")[2])
        if body is None or not kind:
            return self._refuse()
        if kind == "text/html":  # known before the first drawing, so that nothing flashes
            chosen = self.server.app.preferences
            body = body.replace(b"{theme}", chosen.theme.encode()).replace(b"{tone}", chosen.tone.encode()).replace(b"{surface}", chosen.surface.encode()).replace(b"{layout}", chosen.layout.encode())
        self._send(200, body, kind)

    def do_POST(self) -> None:
        length = self.headers.get("Content-Length", "")
        if self._allowed() != "call" or not self.headers.get("Origin") or self.headers.get("Content-Type") != "application/json":
            return self._refuse(403)
        if not length.isdigit() or int(length) > LONGEST:
            return self._refuse(413)
        try:
            message = json.loads(self.rfile.read(int(length)))
            name, args = message["name"], message["args"]
            if not isinstance(name, str) or not isinstance(args, dict):
                raise BadCall("a call has a name and arguments")
            answer: dict[str, Any] = {"value": self.server.app.submit(self.server.app.call(name, args)).result()}
        except (Refused, NotRunning) as problem:
            answer = {"refused": str(problem)}
        except (BadCall, ValueError, KeyError, TypeError) as problem:
            return self._send(400, str(problem).encode())
        self._send(200, json.dumps(answer, ensure_ascii=False).encode(), "application/json")

    def _stream(self) -> None:
        """Everything the page shows, as it happens (server-sent events)."""
        app, waiting = self.server.app, queue.Queue[dict[str, Any]]()

        def listener(message: dict[str, Any]) -> None:  # called in the app's own thread
            if waiting.qsize() > BEHIND:
                with waiting.mutex:
                    waiting.queue.clear()
                app.loop.call_soon(lambda: app.loop.create_task(app.listen(listener)))
            else:
                waiting.put(message)

        self.close_connection = True
        self.send_response(200)
        for name, value in {**HEADERS, "Content-Type": "text/event-stream; charset=utf-8", "Connection": "close"}.items():
            self.send_header(name, value)
        self.end_headers()
        app.submit(app.listen(listener))
        try:
            while True:
                try:
                    message = waiting.get(timeout=10)
                    self.wfile.write(b"data: " + json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode() + b"\n\n")
                except queue.Empty:
                    self.wfile.write(b": still here\n\n")
                self.wfile.flush()
        finally:
            app.loop.call_soon_threadsafe(app.unlisten, listener)
