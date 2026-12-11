"""Switch Board runner.

    python -m switchboard                 run every switched-on job on schedule
    python -m switchboard check           check the AI-TOS API key and say which Discord/email is set up (sends nothing)
    python -m switchboard check --discord also send one test message to each Discord webhook
    python -m switchboard once JOB        run one job now, even if it's switched off (for testing)
"""

from __future__ import annotations

import logging
import signal
import sys

from .clients import AitosApi, CallFailed, Discord, Mailer
from .config import ConfigError, load_settings, load_switches
from .jobs import BY_NAME, Context
from .scheduler import Runner
from .status import make_server, serve_in_background
from .store import Store


def build(settings) -> tuple[Context, Store]:
    ctx = Context(
        api=AitosApi(settings.api_url, settings.api_token),
        discord=Discord(settings.discord_webhook, "AI-TOS Discord"),
        agents_discord=Discord(settings.agents_discord_webhook, "AI-TOS Agents Discord"),
        mailer=Mailer(settings.smtp_host, settings.smtp_port, settings.smtp_user, settings.smtp_password),
        mail_from=settings.smtp_from,
    )
    return ctx, Store(settings.data_dir / "switchboard.db")


def check(ctx: Context, send_discord: bool) -> int:
    ok = True
    try:
        health = ctx.api.get("/v1/health", timeout=10)
        print(f"AI-TOS API: connected, key accepted (AI-TOS says: {health.get('status', 'unknown')})")
    except CallFailed as exc:
        print(f"AI-TOS API: NOT connected. {exc}")
        ok = False
    for d in (ctx.discord, ctx.agents_discord):
        if not d.configured:
            print(f"{d.label}: not set up")
            continue
        if not send_discord:
            print(f"{d.label}: set up (add --discord to send a test message)")
            continue
        try:
            d.send("Switch Board is connected to this channel. (Test message, nothing to do.)")
            print(f"{d.label}: test message sent")
        except CallFailed as exc:
            print(f"{d.label}: FAILED. {exc}")
            ok = False
    print(f"Email: {'set up' if ctx.mailer.configured else 'not set up (only PIN reset needs it)'}")
    return 0 if ok else 1


def main(argv: list[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        settings = load_settings()
        switches = load_switches(settings.jobs_file, set(BY_NAME))
    except ConfigError as exc:
        print(f"Switch Board can't start: {exc}", file=sys.stderr)
        return 2

    for name, on in switches.items():
        job = BY_NAME[name]
        if on and not job.built:
            print(f"Switch Board can't start: {name} is switched on but isn't built yet", file=sys.stderr)
            return 2

    needs_discord = [n for n in ("health_check", "approval_alerts", "daily_check_in", "paper_trading", "pin_reset_email")
                     if switches.get(n)]
    if needs_discord and not settings.discord_webhook:
        print("Switch Board can't start: DISCORD_WEBHOOK_URL isn't set, and these jobs send to Discord: "
              + ", ".join(needs_discord), file=sys.stderr)
        return 2
    if switches.get("agent_traffic") and not settings.agents_discord_webhook:
        print("Switch Board can't start: agent_traffic is on but DISCORD_AGENTS_WEBHOOK_URL isn't set", file=sys.stderr)
        return 2
    if switches.get("pin_reset_email") and not (settings.smtp_host and settings.smtp_user and settings.smtp_password):
        print("Switch Board can't start: pin_reset_email is on but email (SMTP_*) isn't set up", file=sys.stderr)
        return 2

    ctx, store = build(settings)

    if argv[:1] == ["check"]:
        return check(ctx, "--discord" in argv)
    runner = Runner(ctx, store, switches, settings.timezone)
    if argv[:1] == ["once"]:
        if len(argv) < 2 or argv[1] not in BY_NAME or BY_NAME[argv[1]].run is None:
            print("Usage: python -m switchboard once " + "|".join(n for n, j in BY_NAME.items() if j.run))
            return 2
        ok = runner.run_job(BY_NAME[argv[1]])
        print(f"{argv[1]}: {'ok' if ok else 'FAILED'} ({store.states().get(argv[1], {}).get('last_summary')})")
        return 0 if ok else 1

    server = make_server(runner, settings.status_host, settings.status_port)
    serve_in_background(server)
    signal.signal(signal.SIGTERM, lambda *_: runner.stop())
    signal.signal(signal.SIGINT, lambda *_: runner.stop())
    logging.info("Discord: main %s, agents %s. Status on port %s.",
                 "set" if ctx.discord.configured else "NOT SET",
                 "set" if ctx.agents_discord.configured else "not set", settings.status_port)
    runner.loop()
    server.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
