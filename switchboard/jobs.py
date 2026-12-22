"""The AI-TOS jobs, moved over from n8n one for one.

Each job does exactly what its n8n workflow did (05_n8n/workflows/ in the AI-TOS
repo). AI-TOS works out every figure and message; the runner only calls it on
time and forwards the text. Nothing here places, sizes or approves anything.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

from pathlib import Path

from .clients import AitosApi, CallFailed, Discord, Mailer, OpenAI

AUDITOR_PROMPT = (Path(__file__).parent / "prompts" / "governance_auditor.md").read_text()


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
    openai: OpenAI | None = None
    drill: dict = field(default_factory=dict)            # jobs.json "drill": asset, multiplier, strategies
    # Set by the runner: ask for another job to run, e.g. the auditor after a false price.
    trigger: Callable[[str, float, str], None] = lambda name, delay, reason: None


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
    project: str = "ai-tos"          # which project's card it sits under in the app
    # A failure that keeps happening alerts again only after this many minutes (None: every failure alerts).
    # Every failure is still recorded as a failed run.
    realert_after_minutes: int | None = None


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
    """POST /v1/market/prices/fetch. The API also runs the once-a-day new-coin check and the price guard (CP23)."""
    result = _step("Fetch CoinSpot prices", lambda: ctx.api.post("/v1/market/prices/fetch", timeout=30))
    refused = (result.get("price_guard") or {}).get("not_believed") or []
    if refused:
        # A price AI-TOS didn't believe: tell Discord, audit now, and audit again once later prices
        # show whether it was a false price or a real move.
        for alert in result.get("new_alerts") or []:
            if isinstance(alert, dict) and alert.get("text"):
                try:
                    ctx.discord.send(alert["text"])
                except CallFailed:
                    pass
        reason = "Price guard: " + ", ".join(refused) + " price not believed"
        ctx.trigger("governance_auditor", 0, reason)
        ctx.trigger("governance_auditor", 300, reason + " (follow-up: was it a false price?)")
        return "price guard refused " + ", ".join(refused)
    return "prices recorded"


def price_guard_drill(ctx: Context) -> str:
    """Paper (P) drill: a fake price through AI-TOS's price guard. AI-TOS never stores it."""
    body = {"mode": "P", "asset": ctx.drill.get("asset", "BTC"), "multiplier": ctx.drill.get("multiplier", 0.3),
            "strategies": ctx.drill.get("strategies", "all")}
    result = _step("Send the fake price", lambda: ctx.api.post("/v1/drills/price-guard", body, timeout=30))
    for alert in result.get("new_alerts") or []:
        if isinstance(alert, dict) and alert.get("text"):
            _step("Tell Discord", lambda a=alert: ctx.discord.send(a["text"]))
    caught = bool(result.get("caught"))
    paused = ", ".join(f"{p.get('strategy')} ({p.get('asset')})" for p in result.get("paused") or []) or "nothing"
    ctx.trigger("governance_auditor", 0, f"Price guard drill on {body['asset']} x{body['multiplier']}")
    if not caught:
        raise JobFailed("Check the result", f"The price guard MISSED a fake {body['asset']} price "
                                             f"(A${result.get('fake_price')} vs A${result.get('real_price')})")
    return f"caught A${result.get('fake_price')} vs A${result.get('real_price')}; paused {paused}"


def governance_auditor(ctx: Context, reason: str | None = None) -> str:
    """The n8n Governance auditor, one for one; when started by the price guard it also posts to Discord."""
    agent = "/v1/agents/governance_auditor"
    task = reason or "Nightly governance audit"
    started = _step("Start run", lambda: ctx.api.post(agent + "/runs", {"task": task[:200]}, timeout=30))
    if not started.get("accepted"):
        return "not run: " + str(started.get("reason") or "refused by AI-TOS")
    run_id = started["run_id"]
    audit = _step("Today's checks (AI-TOS)", lambda: ctx.api.get("/v1/audit/daily", timeout=30))
    import json as _json
    text, tokens_in, tokens_out, failed = None, 0, 0, False
    try:
        if ctx.openai is None:
            raise CallFailed("OpenAI isn't set up")
        text, tokens_in, tokens_out = ctx.openai.chat(started.get("model") or "gpt-5-mini", AUDITOR_PROMPT,
                                                      _json.dumps(audit))
    except CallFailed:
        failed = True     # a breach is never lost: AI-TOS's own findings go instead
        text = "\n".join([f"Overall: {audit.get('overall')} (the report writer failed; AI-TOS's findings follow as they are)."]
                         + [f"{c.get('status')}: {c.get('title')}: {c.get('detail')}"
                            + "".join(f"\n  - {i.get('finding')}" for i in c.get("items") or [] if isinstance(i, dict) and i.get("finding"))
                            for c in audit.get("checks") or []])
    label = {"OK": "all rules kept", "WARNING": "items to check", "CRITICAL": "breaches found"}.get(audit.get("overall"), "result")
    subject = (f"Price guard audit {audit.get('day')}: {label}" if reason else f"Nightly audit {audit.get('day')}: {label}")
    _step("Send to the assistant", lambda: ctx.api.post(agent + "/messages", {
        "to": "assistant", "kind": audit.get("message_kind", "REPORT"), "subject": subject,
        "body": text[:7900], "run_id": run_id}, timeout=30))
    finish = {"status": "FAILED" if failed else "SUCCEEDED", "input_tokens": tokens_in, "output_tokens": tokens_out}
    if failed:
        finish["error"] = "Report writer failed; raw findings sent instead"
    _step("Finish run", lambda: ctx.api.post(f"{agent}/runs/{run_id}/finish", finish, timeout=30))
    if reason:
        _step("Tell Discord", lambda: ctx.discord.send(f"**Governance auditor: {subject}**\n{text}"[:1990]))
    return subject + (" (raw findings: report writer failed)" if failed else "")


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


WATCH_CALLER = {"X-AITOS-Caller": "switchboard:paper_trading"}


def paper_trading(ctx: Context) -> str:
    """Watcher, then runner (P only). Discord only when a whole strategy reaches its goal.

    Switch Board only orchestrates: AI-TOS decides every entry, exit and amount. If the watcher call fails
    (after one retry 5 seconds later) the job fails visibly, with the HTTP status and error, and the runner is
    NOT called that minute: no new paper trade opens while open trades' stops and targets can't be checked.
    If the watcher completed but some trade checks failed (status PARTIAL), the runner still runs and the job
    is then reported as failed with those details."""
    try:
        watched = ctx.api.post("/v1/paper/watch", timeout=30, tries=2, wait=5, headers=WATCH_CALLER)
    except CallFailed as exc:
        raise JobFailed("POST /v1/paper/watch",
                        f"{exc}. The runner was not called, so no new paper trade (P) opened this minute.") from None
    try:
        ctx.api.post("/v1/paper/run", timeout=30)
    except CallFailed as exc:
        raise JobFailed("POST /v1/paper/run", str(exc)) from None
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
    summary = watched.get("summary") if isinstance(watched.get("summary"), dict) else {}
    status = watched.get("status") or "OK"
    if status == "PARTIAL":
        bad = [f"{f.get('asset')} {str(f.get('trade', ''))[:8]}: {f.get('error_type')}: {f.get('error')}"
               for f in (watched.get("failed") or []) if isinstance(f, dict)]
        bad += [f"{e.get('step')}: {e.get('error_type')}: {e.get('error')}"
                for e in (watched.get("errors") or []) if isinstance(e, dict)]
        raise JobFailed("POST /v1/paper/watch (partial)",
                        f"{summary.get('failed', len(bad))} trade check(s) failed: " + "; ".join(bad)[:1500])
    done = (f"watched {summary.get('open_found', '?')} open, closed {summary.get('closed', 0)}"
            if summary else "checked")
    return done + (f", {len(lines)} milestone(s)" if lines else "")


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
        "Tells Discord, then the app, whenever another job fails."),
    Job("paper_trading", "Paper trading (P)", Schedule(every_minutes=1), paper_trading,
        "Watcher closes paper trades at stop or target, runner opens new ones. Discord only when a strategy reaches its goal. "
        "A failed watcher call fails the job (and skips the runner); a lasting failure alerts again every 30 minutes.",
        realert_after_minutes=30),
    Job("pin_reset_email", "PIN reset email", Schedule(every_minutes=1), pin_reset_email,
        "Emails your Forgot PIN code.", needs=("email",)),
    Job("agent_traffic", "Agent traffic", Schedule(every_minutes=1), agent_traffic,
        "Copies agent messages to #ai-tos-agents.", needs=("agents_discord",)),
    Job("governance_auditor", "Governance auditor", Schedule(daily_at=(23, 0)), governance_auditor,
        "Nightly rules check written up by an AI agent (gpt-5-mini), sent to the assistant.", needs=("openai",)),
    Job("price_guard_drill", "Price guard drill (P)", None, price_guard_drill,
        "Sends AI-TOS a fake price to prove the price guard pauses the chosen paper (P) strategies. Never stored. "
        "Run it by hand: python -m switchboard once price_guard_drill"),
    Job("assistant_inbox", "Assistant inbox", Schedule(every_minutes=15), None,
        "Summarises agent messages for you. Not built in Switch Board yet.", built=False),
)

BY_NAME = {job.name: job for job in JOBS}


@dataclass(frozen=True)
class Project:
    id: str
    name: str
    about: str


# The app opens on this list: you pick a project first, then see only its jobs.
PROJECTS: tuple[Project, ...] = (
    Project("ai-tos", "AI-TOS", "Paper (P) trading system: prices, checks, alerts, paper trades and its AI agents."),
)
