"""Settings for the Switch Board runner.

Secrets come only from environment variables (deploy/switchboard.env on the VPS,
never committed). Which jobs are switched on comes from jobs.json, which only
changes by a pull request that the owner merges.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

MIN_TOKEN = 32
ROOT = Path(__file__).resolve().parent.parent


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Settings:
    api_url: str
    api_token: str = field(repr=False)
    discord_webhook: str | None = field(default=None, repr=False)
    agents_discord_webhook: str | None = field(default=None, repr=False)
    smtp_host: str | None = None
    smtp_port: int = 465
    smtp_user: str | None = None
    smtp_password: str | None = field(default=None, repr=False)
    smtp_from: str | None = None
    openai_key: str | None = field(default=None, repr=False)
    data_dir: Path = Path("/data")
    status_host: str = "0.0.0.0"
    status_port: int = 8200
    timezone: str = "Australia/Perth"
    jobs_file: Path = ROOT / "jobs.json"
    github_owner: str = "neyshanaddo-Chat"
    github_token: str | None = field(default=None, repr=False)


def _webhook(name: str) -> str | None:
    value = (os.environ.get(name) or "").strip()
    if not value:
        return None
    if not value.startswith("https://discord.com/api/webhooks/") and not value.startswith("https://discordapp.com/api/webhooks/"):
        raise ConfigError(f"{name} must be a Discord webhook address (https://discord.com/api/webhooks/...)")
    return value


def load_settings() -> Settings:
    token = (os.environ.get("AITOS_API_TOKEN") or "").strip()
    if len(token) < MIN_TOKEN:
        raise ConfigError(f"AITOS_API_TOKEN must be set (at least {MIN_TOKEN} characters)")
    return Settings(
        api_url=(os.environ.get("AITOS_API_URL") or "http://ai-tos-api:8100").rstrip("/"),
        api_token=token,
        discord_webhook=_webhook("DISCORD_WEBHOOK_URL"),
        agents_discord_webhook=_webhook("DISCORD_AGENTS_WEBHOOK_URL"),
        smtp_host=os.environ.get("SMTP_HOST") or None,
        smtp_port=int(os.environ.get("SMTP_PORT") or 465),
        smtp_user=os.environ.get("SMTP_USER") or None,
        smtp_password=os.environ.get("SMTP_PASSWORD") or None,
        smtp_from=os.environ.get("SMTP_FROM") or os.environ.get("SMTP_USER") or None,
        openai_key=(os.environ.get("OPENAI_API_KEY") or "").strip() or None,
        data_dir=Path(os.environ.get("SWITCHBOARD_DATA_DIR") or "/data"),
        status_host=os.environ.get("SWITCHBOARD_STATUS_HOST") or "0.0.0.0",
        status_port=int(os.environ.get("SWITCHBOARD_STATUS_PORT") or 8200),
        jobs_file=Path(os.environ.get("SWITCHBOARD_JOBS_FILE") or ROOT / "jobs.json"),
        github_owner=(os.environ.get("GITHUB_OWNER") or "neyshanaddo-Chat").strip(),
        github_token=(os.environ.get("GITHUB_TOKEN") or "").strip() or None,
    )


def load_switches(path: Path, known: set[str]) -> dict[str, bool]:
    """Which jobs are on. Unknown names are refused so a typo can't go unnoticed."""
    try:
        raw = json.loads(Path(path).read_text())
    except FileNotFoundError:
        raise ConfigError(f"{path} is missing") from None
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{path} is not valid JSON: {exc}") from None
    switches = raw.get("jobs") if isinstance(raw, dict) else None
    if isinstance(switches, dict):
        switches = {k: v for k, v in switches.items() if not k.startswith("_")}
    if not isinstance(switches, dict):
        raise ConfigError(f'{path} must look like {{"jobs": {{"price_feed": true, ...}}}}')
    unknown = set(switches) - known
    if unknown:
        raise ConfigError(f"{path} names jobs that don't exist: {', '.join(sorted(unknown))}")
    for name, on in switches.items():
        if not isinstance(on, bool):
            raise ConfigError(f"{path}: {name} must be true or false")
    return {name: switches.get(name, False) for name in known}


def load_extras(path: Path) -> tuple[dict, dict[str, bool]]:
    """jobs.json's "drill" settings and "triggers" switches (both optional)."""
    raw = json.loads(Path(path).read_text())
    drill = raw.get("drill") or {}
    if not isinstance(drill, dict):
        raise ConfigError(f"{path}: drill must be an object")
    strategies = drill.get("strategies", "all")
    if not (strategies == "all" or (isinstance(strategies, list) and strategies and all(isinstance(x, str) for x in strategies))):
        raise ConfigError(f'{path}: drill.strategies must be "all" or a list of strategy names')
    triggers = {k: v for k, v in (raw.get("triggers") or {}).items() if not k.startswith("_")}
    for k, v in triggers.items():
        if k not in KNOWN_TRIGGERS or not isinstance(v, bool):
            raise ConfigError(f"{path}: triggers.{k} is not a known true/false switch")
    return drill, {k: triggers.get(k, False) for k in KNOWN_TRIGGERS}


KNOWN_TRIGGERS = ("auditor_on_price_guard",)
