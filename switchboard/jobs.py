"""The AI-TOS jobs, moved over from n8n one for one.

Each job does exactly what its n8n workflow did (05_n8n/workflows/ in the AI-TOS
repo). AI-TOS works out every figure and message; the runner only calls it on
time and forwards the text. Nothing here places, sizes or approves anything.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

from .clients import AitosApi, CallFailed, Discord, Mailer


class JobFailed(Exception):
    def __init__(self, step: str, message: str) -> None:
        super().__init__(message)
        self.step = step
        self.message = message


@dataclass
class Context:
    api: AitosApi
    discord: Discord            # "AI-TOS Discord": the main AI-TOS channel
    agents_discord: Discord     # "AI-TOS Agents Discord": #ai-tos-agents
    mailer: Mailer
    mail_from: str | None = None
    sleep: Callable[[float], None] = time.sleep


@dataclass(frozen=True)
class Schedule:
    every_minutes: int | None = None
    daily_at: tuple[int, int] | None = None   # (hour, minute), Perth time

    def describe(self) -> str:
        if self.daily_at:
            h, m = self.daily_at
            return f"Every day at {h:02d}:{m:02d}"
        if self.every_minutes == 1:
            return "Every minute"
        if self.every_minutes:
            return f"Every {self.every_minutes} minutes"
        return "When another job fails"


@dataclass(frozen=True)
class Job:
    name: str
    title: str
    schedule: Schedule | None
    run: Callable[[Context], str] | None
    about: str
    quiet_failures: bool = False     # n8n "continue on error": record it, but don't alert
    built: bool = True
    needs: tuple[str, ...] = field(default_factory=tuple)


def _step(name: str, fn: Callable[[], Any]) -> Any:
    try:
        return fn()
    except CallFailed as exc:
        raise JobFailed(name, str(exc)) from None


def _forward_new_alerts(ctx: Context, result: dict, step: str) -> str:
    alerts = [a for a in (result.get("new_alerts") or []) if isinstance(a, dict) and a.get("text")]
    for alert in alerts:
        _step(step, lambda a=alert: ctx.discord.send(a["text"]))
    return f"{len(alerts)} sent to Discord" if alerts else "nothing new"


# --- The five jobs that are live today -----------------------------------------

def price_feed(ctx: Context) -> str:
    """POST /v1/market/prices/fetch. The API also runs the once-a-day new-coin check."""
    _step("Fetch CoinSpot prices", lambda: ctx.api.post("/v1/market/prices/fetch", timeout=30))
    return "prices recorded"


def health_check(ctx: Context) -> str:
    result = _step("Check AI-TOS health", lambda: ctx.api.post("/v1/checks/health", tries=2, wait=5))
    return _forward_new_alerts(ctx, result, "Tell Discord")


def approval_alerts(ctx: Context) -> str:
    result = _step("Find new approvals", lambda: ctx.api.post("/v1/checks/approvals", tries=2, wait=5))
    return _forward_new_alerts(ctx, result, "Tell Discord")


def daily_check_in(ctx: Context) -> str:
    result = _step("Build the daily check-in", lambda: ctx.api.post("/v1/reports/daily", tries=2, wait=5))
    return _forward_new_alerts(ctx, result, "Tell Discord")


def error_catcher(ctx: Context, job_title: str, step: str, message: str, run_id: str) -> list[str]:
    """Discord FIRST, so the alert still arrives when AI-TOS is down; then the app's alert list.

    Both steps carry on if the other fails. Returns what went wrong, if anything.
    """
    problems = []
    text = f"**[CRITICAL] Switch Board job failed: {job_title}**\nStep: {step}\n{message}"
    try:
        ctx.discord.send(text[:1900])
    except CallFailed as exc:
        problems.append(str(exc))
    try:
        ctx.api.post("/v1/notifications", {
            "source": "switchboard",
            "category": "ALERT",
            "severity": "CRITICAL",
            "title": f"Job failed: {job_title}"[:200],
            "body": f"Step: {step}\n{message}"[:4000],
            "link": "/automations",
            "dedupe_key": f"switchboard-error:{run_id}"[:200],
        })
    except CallFailed as exc:
        problems.append(str(exc))
    return problems


# --- Built, switched off (same as in n8n) --------------------------------------

def _money(n: Any) -> str:
    n = float(n)
    return ("+" if n >= 0 else "-") + f"A${abs(n):.2f}"


def paper_trading(ctx: Context) -> str:
    """Watcher then runner (P only). Discord only when a whole strategy reaches its goal."""
    try:
        watched = ctx.api.post("/v1/paper/watch", timeout=30)
    except CallFailed:
        watched = {}          # n8n: continue on error; next minute tries again
    try:
        ctx.api.post("/v1/paper/run", timeout=30)
    except CallFailed:
        pass
    lines = [
        f"Paper trading (P): {m.get('strategy')} has reached its goal of {m.get('strategy_target')} trades. "
        f"{m.get('strategy_wins')} of {m.get('strategy_closed')} won, net {_money(m.get('strategy_net_aud', 0))} "
        "after costs. It is ready for your validation review in the app."
        for m in (watched.get("milestones") or []) if isinstance(m, dict) and m.get("strategy_complete")
    ]
    if lines:
        try:
            ctx.discord.send("\n".join(lines))
        except CallFailed:
            pass
    return f"{len(lines)} milestone(s)" if lines else "checked"


def pin_reset_email(ctx: Context) -> str:
    """Emails a waiting Forgot-PIN code. Discord is told a code went out, never the code."""
    try:
        outbox = ctx.api.post("/v1/pin-reset/outbox", timeout=15)
    except CallFailed:
        return "outbox not reachable"
    mail = outbox.get("mail")
    if not mail:
        return "nothing waiting"
    sender = f"AI-TOS <{mail.get('from') or ctx.mail_from}>"
    text = (f"Your AI-TOS PIN reset code is {mail['code']}\n\n"
            f"It works for {mail.get('minutes', 10)} minutes. Type it in the phone app to choose a new PIN.\n\n"
            "If you didn't ask for this, someone on your Tailscale network opened the app's Forgot PIN screen. "
            "They can't reset it without this code.")
    subject = f"Your AI-TOS PIN reset code: {mail['code']}"

    def send_mail():
        try:
            ctx.mailer.send(sender, mail["to"], subject, text)
        except CallFailed:
            ctx.sleep(5)
            ctx.mailer.send(sender, mail["to"], subject, text)

    _step("Email the code", send_mail)
    try:
        ctx.discord.send("AI-TOS app: a PIN reset code was just emailed to you. "
                         "If that wasn't you, ignore the email and the PIN stays as it is.")
    except CallFailed:
        pass
    return "code emailed"


def agent_traffic(ctx: Context) -> str:
    """Copies agent messages to #ai-tos-agents. A message is marked copied only after Discord accepts it."""
    pending = _step("Messages waiting to be copied",
                    lambda: ctx.api.get("/v1/agents/messages/pending-copies?limit=20", tries=2, wait=5))
    copied = 0
    for msg in pending.get("pending") or []:
        if not isinstance(msg, dict) or not msg.get("message_id"):
            continue
        try:
            ctx.agents_discord.send(msg.get("text") or "", tries=2, wait=5)
        except CallFailed:
            continue          # stays uncopied; tried again next minute
        _step("Record as copied",
              lambda m=msg: ctx.api.post(f"/v1/agents/messages/{m['message_id']}/copied", tries=2, wait=5))
        copied += 1
    return f"{copied} copied"


JOBS: tuple[Job, ...] = (
    Job("price_feed", "Price feed", Schedule(every_minutes=1), price_feed,
        "Records the AUD price of each coin from CoinSpot. Quiet when it fails: the Health check raises one stale-price alert.",
        quiet_failures=True),
    Job("health_check", "Health check", Schedule(every_minutes=5), health_check,
        "AI-TOS checks itself and new problems go to Discord (a lasting problem repeats once per 6 hours)."),
    Job("approval_alerts", "Approval alerts", Schedule(every_minutes=5), approval_alerts,
        "Tells you once about each new thing waiting for your decision in the app."),
    Job("daily_check_in", "Daily check-in", Schedule(daily_at=(20, 0)), daily_check_in,
        "Your 24-hour review, sent to Discord once a day."),
    Job("error_catcher", "Error catcher", None, None,
        "Tells Discord, then the app, whenever another job fails. Always on while the runner runs."),
    Job("paper_trading", "Paper trading (P)", Schedule(every_minutes=1), paper_trading,
        "Watcher closes paper trades at stop or target, runner opens new ones. Discord only when a strategy reaches its goal."),
    Job("pin_reset_email", "PIN reset email", Schedule(every_minutes=1), pin_reset_email,
        "Emails your Forgot PIN code.", needs=("email",)),
    Job("agent_traffic", "Agent traffic", Schedule(every_minutes=1), agent_traffic,
        "Copies agent messages to #ai-tos-agents.", needs=("agents_discord",)),
    Job("governance_auditor", "Governance auditor", Schedule(daily_at=(23, 0)), None,
        "Nightly rules check written up by an AI agent. Not built in Switch Board yet.", built=False),
    Job("assistant_inbox", "Assistant inbox", Schedule(every_minutes=15), None,
        "Summarises agent messages for you. Not built in Switch Board yet.", built=False),
)

BY_NAME = {job.name: job for job in JOBS}
