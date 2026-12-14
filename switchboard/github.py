"""The owner's GitHub repos, so the app can list every repo as a project.

Read-only: one GET to GitHub's public API about once an hour, in the background, so the
app never waits on GitHub. Without a token only public repos are listed; with GITHUB_TOKEN
(a read-only, fine-grained token in switchboard.env) private repos are listed too.
Nothing here can change a repo.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable

API = "https://api.github.com"
REFRESH_SECONDS = 3600
RETRY_SECONDS = 300


def _clip(value: Any, n: int) -> str:
    return str(value or "")[:n]


class RepoList:
    def __init__(self, owner: str, token: str | None = None, opener: Callable = urllib.request.urlopen,
                 clock: Callable[[], float] = time.time) -> None:
        self.owner = owner
        self._token = token
        self._open = opener
        self._clock = clock
        self._lock = threading.Lock()
        self._repos: list[dict[str, Any]] = []
        self._error: str | None = None
        self._fetched_at = 0.0
        self._next_try = 0.0
        self._busy = False

    def _url(self) -> str:
        if self._token:
            return f"{API}/user/repos?affiliation=owner&per_page=100&sort=pushed"
        return f"{API}/users/{self.owner}/repos?per_page=100&sort=pushed"

    def fetch(self) -> None:
        """One read from GitHub. Keeps the last good list if GitHub can't be reached."""
        req = urllib.request.Request(self._url(), headers={
            "Accept": "application/vnd.github+json", "User-Agent": "switchboard"})
        if self._token:
            req.add_header("Authorization", f"Bearer {self._token}")
        try:
            with self._open(req, timeout=15) as res:
                raw = json.loads(res.read() or b"[]")
            if not isinstance(raw, list):
                raise ValueError("unexpected reply")
            repos = [{
                "name": _clip(r.get("name"), 100),
                "about": _clip(r.get("description"), 300),
                "url": _clip(r.get("html_url"), 300),
                "private": bool(r.get("private")),
                "pushed_at": _clip(r.get("pushed_at"), 40) or None,
            } for r in raw if isinstance(r, dict) and r.get("name") and not r.get("archived")
                and str((r.get("owner") or {}).get("login", self.owner)).lower() == self.owner.lower()]
            with self._lock:
                self._repos, self._error = repos, None
                self._fetched_at = self._clock()
                self._next_try = self._fetched_at + REFRESH_SECONDS
        except urllib.error.HTTPError as exc:
            self._failed(f"GitHub said {exc.code}")
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            self._failed(f"can't reach GitHub ({type(exc).__name__})")
        finally:
            self._busy = False

    def _failed(self, why: str) -> None:
        with self._lock:
            self._error = why
            self._next_try = self._clock() + RETRY_SECONDS

    def current(self) -> tuple[list[dict[str, Any]], str | None]:
        """The cached list, starting a background refresh when it's due."""
        with self._lock:
            due = not self._busy and self._clock() >= self._next_try
            if due:
                self._busy = True
            repos, error = list(self._repos), self._error
        if due:
            threading.Thread(target=self.fetch, daemon=True).start()
        return repos, error
