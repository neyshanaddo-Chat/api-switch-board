"""A stand-in AI-TOS API and a stand-in Discord webhook, on local ports."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from switchboard.clients import AitosApi, Discord, Mailer
from switchboard.jobs import Context
from switchboard.store import Store

TOKEN = "t" * 40


class Fake:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict | None, str | None]] = []
        self.replies: dict[tuple[str, str], tuple[int, dict]] = {}
        self.headers: list[dict[str, str]] = []   # every request's headers, in order (same order as calls)
        self.server = None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def paths(self) -> list[str]:
        return [f"{m} {p}" for m, p, _, _ in self.calls]


def _serve(fake: Fake) -> Fake:
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _handle(self, method):
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length)) if length else None
            fake.calls.append((method, self.path, body, self.headers.get("Authorization")))
            fake.headers.append(dict(self.headers))
            status, payload = fake.replies.get((method, self.path.split("?")[0]), (200, {}))
            raw = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            self._handle("GET")

        def do_POST(self):
            self._handle("POST")

    fake.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=fake.server.serve_forever, daemon=True).start()
    return fake


@pytest.fixture
def api():
    fake = _serve(Fake())
    yield fake
    fake.server.shutdown()


@pytest.fixture
def discord():
    fake = _serve(Fake())
    fake.replies[("POST", "/main")] = (204, {})
    fake.replies[("POST", "/agents")] = (204, {})
    yield fake
    fake.server.shutdown()


class FakeMailer(Mailer):
    def __init__(self, fail_times: int = 0) -> None:
        super().__init__("smtp.example", 465, "me", "pw")
        self.sent: list[tuple[str, str, str, str]] = []
        self.fail_times = fail_times

    def send(self, sender, to, subject, text):
        from switchboard.clients import CallFailed
        if self.fail_times:
            self.fail_times -= 1
            raise CallFailed("email: SMTPServerDisconnected")
        self.sent.append((sender, to, subject, text))


@pytest.fixture
def ctx(api, discord):
    no_wait = lambda s: None  # noqa: E731
    return Context(
        api=AitosApi(api.url, TOKEN, sleep=no_wait),
        discord=Discord(discord.url + "/main", "AI-TOS Discord", sleep=no_wait),
        agents_discord=Discord(discord.url + "/agents", "AI-TOS Agents Discord", sleep=no_wait),
        mailer=FakeMailer(),
        mail_from="me@example.com",
        sleep=no_wait,
    )


@pytest.fixture
def store():
    return Store(":memory:")
