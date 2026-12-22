"""The three things the runner talks to: the AI-TOS API, Discord webhooks and email.

Standard library only. Keys and webhook addresses are never logged or put in
error messages.
"""

from __future__ import annotations

import json
import smtplib
import ssl
import time
import urllib.error
import urllib.request
from email.message import EmailMessage
from typing import Any, Callable

DISCORD_LIMIT = 2000


class CallFailed(Exception):
    """A call that failed after its retries. The message is safe to show and to send to Discord."""


def _read_error(exc: urllib.error.HTTPError) -> str:
    try:
        body = exc.read().decode("utf-8", "replace")
        detail = json.loads(body).get("error") if body.startswith("{") else body
    except Exception:  # noqa: BLE001 - best effort only
        detail = ""
    return f"HTTP {exc.code}" + (f": {str(detail)[:300]}" if detail else "")


class AitosApi:
    def __init__(self, base_url: str, token: str, opener: Callable = urllib.request.urlopen,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.base_url = base_url.rstrip("/")
        self._token = token
        self._open = opener
        self._sleep = sleep

    def call(self, method: str, path: str, body: dict | None = None, timeout: float = 20,
             tries: int = 1, wait: float = 5, headers: dict[str, str] | None = None) -> dict[str, Any]:
        """One API call. tries=2, wait=5 matches the n8n steps that had "retry on fail"."""
        data = json.dumps(body if body is not None else {}).encode() if method == "POST" else None
        last = "no attempt"
        for attempt in range(1, tries + 1):
            req = urllib.request.Request(self.base_url + path, data=data, method=method)
            req.add_header("Authorization", f"Bearer {self._token}")
            if data is not None:
                req.add_header("Content-Type", "application/json")
            for name, value in (headers or {}).items():
                req.add_header(name, value)
            try:
                with self._open(req, timeout=timeout) as res:
                    raw = res.read()
                return json.loads(raw) if raw else {}
            except urllib.error.HTTPError as exc:
                last = _read_error(exc)
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last = f"can't reach AI-TOS ({getattr(exc, 'reason', exc)})"
            except json.JSONDecodeError:
                last = "AI-TOS replied with something that isn't JSON"
            if attempt < tries:
                self._sleep(wait)
        raise CallFailed(f"{method} {path}: {last}")

    def post(self, path: str, body: dict | None = None, **kw) -> dict[str, Any]:
        return self.call("POST", path, body, **kw)

    def get(self, path: str, **kw) -> dict[str, Any]:
        return self.call("GET", path, None, **kw)


class Discord:
    """One Discord webhook. Mentions are switched off so a message can never ping @everyone."""

    def __init__(self, webhook: str | None, label: str, opener: Callable = urllib.request.urlopen,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self._webhook = webhook
        self.label = label
        self._open = opener
        self._sleep = sleep

    @property
    def configured(self) -> bool:
        return bool(self._webhook)

    def send(self, text: str, tries: int = 1, wait: float = 5) -> None:
        if not self._webhook:
            raise CallFailed(f"{self.label} isn't set up (no webhook address)")
        text = (text or "").strip()
        if not text:
            return
        payload = json.dumps({"content": text[:DISCORD_LIMIT], "allowed_mentions": {"parse": []}}).encode()
        last = "no attempt"
        failures = rate_limits = 0
        while failures < tries and rate_limits < 3:
            req = urllib.request.Request(self._webhook, data=payload, method="POST")
            req.add_header("Content-Type", "application/json")
            req.add_header("User-Agent", "switchboard (private runner)")
            try:
                with self._open(req, timeout=15):
                    return
            except urllib.error.HTTPError as exc:
                last = f"HTTP {exc.code}"
                if exc.code == 429:   # rate limited: wait as Discord says (capped at 10 s), doesn't use up a try
                    rate_limits += 1
                    try:
                        retry_after = float(json.loads(exc.read() or b"{}").get("retry_after", 2))
                    except Exception:  # noqa: BLE001
                        retry_after = 2
                    self._sleep(min(retry_after, 10))
                    continue
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last = f"can't reach Discord ({getattr(exc, 'reason', exc)})"
            failures += 1
            if failures < tries:
                self._sleep(wait)
        raise CallFailed(f"{self.label}: {last}")


class Mailer:
    def __init__(self, host: str | None, port: int, user: str | None, password: str | None,
                 smtp_factory: Callable = smtplib.SMTP_SSL) -> None:
        self.host, self.port, self.user = host, port, user
        self._password = password
        self._smtp = smtp_factory

    @property
    def configured(self) -> bool:
        return bool(self.host and self.user and self._password)

    def send(self, sender: str, to: str, subject: str, text: str) -> None:
        if not self.configured:
            raise CallFailed("Email isn't set up (SMTP_HOST, SMTP_USER and SMTP_PASSWORD)")
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = sender, to, subject
        msg.set_content(text)
        try:
            with self._smtp(self.host, self.port, context=ssl.create_default_context(), timeout=20) as smtp:
                smtp.login(self.user, self._password)
                smtp.send_message(msg)
        except (smtplib.SMTPException, OSError) as exc:
            raise CallFailed(f"email: {type(exc).__name__}") from None


class OpenAI:
    """Chat completions for the AI-TOS agents. The key is the auditor's own OpenAI project key."""

    URL = "https://api.openai.com/v1/chat/completions"

    def __init__(self, api_key: str | None, opener: Callable = urllib.request.urlopen,
                 sleep: Callable[[float], None] = time.sleep, url: str | None = None) -> None:
        self._key = api_key
        self._open = opener
        self._sleep = sleep
        self.url = url or self.URL

    @property
    def configured(self) -> bool:
        return bool(self._key)

    def chat(self, model: str, system: str, user: str, tries: int = 2, wait: float = 10) -> tuple[str, int, int]:
        """Returns (text, input_tokens, output_tokens)."""
        if not self._key:
            raise CallFailed("OpenAI isn't set up (OPENAI_API_KEY)")
        payload = json.dumps({"model": model, "messages": [{"role": "system", "content": system},
                                                           {"role": "user", "content": user}]}).encode()
        last = "no attempt"
        for attempt in range(1, tries + 1):
            req = urllib.request.Request(self.url, data=payload, method="POST")
            req.add_header("Authorization", f"Bearer {self._key}")
            req.add_header("Content-Type", "application/json")
            try:
                with self._open(req, timeout=90) as res:
                    data = json.loads(res.read())
                text = (data.get("choices") or [{}])[0].get("message", {}).get("content") or ""
                usage = data.get("usage") or {}
                if text.strip():
                    return text.strip(), int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)
                last = "empty reply"
            except urllib.error.HTTPError as exc:
                last = f"HTTP {exc.code}"
            except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
                last = f"can't reach OpenAI ({type(exc).__name__})"
            if attempt < tries:
                self._sleep(wait)
        raise CallFailed(f"OpenAI: {last}")
