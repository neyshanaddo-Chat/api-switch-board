"""Runs each switched-on job on time, in Perth time, one copy of a job at a time."""

from __future__ import annotations

import logging
import threading
import time
import uuid
from datetime import datetime, timedelta
from typing import Callable
from zoneinfo import ZoneInfo

from .clients import CallFailed
from .jobs import BY_NAME, Context, Job, JobFailed, Schedule, error_catcher
from .store import Store

log = logging.getLogger("switchboard")


def next_run(schedule: Schedule, after: datetime) -> datetime:
    """The first scheduled time strictly after `after` (a timezone-aware time)."""
    if schedule.daily_at:
        h, m = schedule.daily_at
        candidate = after.replace(hour=h, minute=m, second=0, microsecond=0)
        if candidate <= after:
            candidate = (candidate + timedelta(days=1)).replace(hour=h, minute=m)
        return candidate
    n = schedule.every_minutes or 1
    base = after.replace(second=0, microsecond=0)
    minutes = base.hour * 60 + base.minute
    step = n - (minutes % n)
    candidate = base + timedelta(minutes=step)
    return candidate


class SwitchRefused(Exception):
    """A switch the app asked for that isn't allowed. The message is shown to the owner."""


# Jobs that send to the main Discord channel, so they can't be switched on without it.
NEEDS_MAIN_DISCORD = ("health_check", "approval_alerts", "daily_check_in", "paper_trading", "pin_reset_email")


class Runner:
    def __init__(self, ctx: Context, store: Store, switches: dict[str, bool], tz: str = "Australia/Perth",
                 clock: Callable[[], float] = time.time, triggers: dict[str, bool] | None = None,
                 timer: Callable = threading.Timer) -> None:
        self.ctx = ctx
        self.triggers = dict(triggers or {})
        self._timer = timer
        self._last_trigger: dict[tuple[str, float], float] = {}
        ctx.trigger = self.trigger
        self.store = store
        self.switches = dict(switches)
        self.tz = ZoneInfo(tz)
        self._clock = clock
        self._running: set[str] = set()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self.repos = None          # set in __main__: the GitHub repos the app lists as projects
        self.workflows = None      # set in __main__: jobs moved to the workflow engine run there instead
        self.started_at = self.now()

    def now(self) -> datetime:
        return datetime.fromtimestamp(self._clock(), self.tz)

    def schedulable(self) -> list[Job]:
        return [BY_NAME[n] for n, on in self.switches.items()
                if on and BY_NAME[n].run is not None and BY_NAME[n].schedule is not None]

    def trigger(self, name: str, delay: float, reason: str) -> None:
        """A job asks for another job (only the auditor, after the price guard, today). Allowed only when the
        matching trigger switch in jobs.json is on. At most one per job and delay every 4 minutes."""
        if name != "governance_auditor" or not self.triggers.get("auditor_on_price_guard"):
            return
        now = self._clock()
        key = (name, delay)
        if now - self._last_trigger.get(key, -1e9) < 240:
            return
        self._last_trigger[key] = now
        t = self._timer(delay, self.run_job, args=(BY_NAME[name],), kwargs={"reason": reason})
        t.daemon = True
        t.start()

    def switchable(self, name: str) -> str | None:
        """Why this job can't be switched from the app, or None if it can."""
        job = BY_NAME.get(name)
        if job is None:
            return "There's no job with that name."
        if not job.built:
            return f"{job.title} isn't built in Switch Board yet."
        if name != "error_catcher" and (job.run is None or job.schedule is None):
            return f"{job.title} never runs on a schedule. It's run by hand (see the runbook)."
        return None

    def set_switch(self, name: str, on: bool, source: str = "app") -> dict:
        """The owner switches one job on or off in the app. Saved, logged, announced. Paper (P) jobs only exist."""
        why = self.switchable(name)
        if why:
            raise SwitchRefused(why)
        job = BY_NAME[name]
        if on:
            if name in NEEDS_MAIN_DISCORD and not self.ctx.discord.configured:
                raise SwitchRefused(f"{job.title} sends to Discord, and DISCORD_WEBHOOK_URL isn't set on the server.")
            if "agents_discord" in job.needs and not self.ctx.agents_discord.configured:
                raise SwitchRefused(f"{job.title} needs DISCORD_AGENTS_WEBHOOK_URL set on the server first.")
            if "email" in job.needs and not (self.ctx.mailer and self.ctx.mailer.configured):
                raise SwitchRefused(f"{job.title} needs email (SMTP_*) set up on the server first.")
        was = self.switches.get(name, False)
        at = self.store.set_switch(name, on, source)
        self.switches[name] = on
        self._wake.set()
        if was != on:
            self._announce(job, on, source)
        log.info("%s switched %s from the %s", name, "ON" if on else "OFF", source)
        return {"job": name, "on": on, "changed_at": at}

    def _announce(self, job: Job, on: bool, source: str) -> None:
        state = "ON" if on else "OFF"
        text = f"**Switch Board: {job.title} switched {state}** from the {source}."
        if job.name == "error_catcher" and not on:
            text += " Job failures will no longer be reported."
        try:
            self.ctx.discord.send(text)
        except CallFailed as exc:
            log.warning("Couldn't tell Discord about the switch: %s", exc)
        try:
            self.ctx.api.post("/v1/notifications", {
                "source": "switchboard", "category": "SYSTEM", "severity": "INFO",
                "title": f"{job.title} switched {state}"[:200],
                "body": f"Switched {state} in the Switch Board {source}."[:4000],
                "link": "/automations",
                "dedupe_key": f"switchboard-switch:{job.name}:{uuid.uuid4().hex}"[:200],
            })
        except CallFailed as exc:
            log.warning("Couldn't record the switch in AI-TOS: %s", exc)

    def run_job(self, job: Job, reason: str | None = None, slot: datetime | None = None) -> bool:
        """Run one job now. Returns True if it succeeded. Never raises."""
        with self._lock:
            if job.name in self._running:
                log.warning("%s is still running from last time; skipped this turn", job.name)
                return False
            self._running.add(job.name)
        day = self.now().date().isoformat()
        run_id = uuid.uuid4().hex
        try:
            if self.workflows is not None and self.workflows.mode(job.name) == "workflow":
                summary = self._run_as_workflow(job, reason, slot)
                if summary is None:
                    return True      # this time slot already ran (restart or repeat): nothing to do
            else:
                summary = job.run(self.ctx, reason=reason) if reason else job.run(self.ctx)
            self.store.record(job.name, True, summary, day)
            return True
        except JobFailed as exc:
            self._failed(job, run_id, exc.step, exc.message, day)
            return False
        except Exception as exc:  # noqa: BLE001 - a bug in a job must never stop the runner
            self._failed(job, run_id, "inside the runner", f"{type(exc).__name__}: {exc}"[:500], day)
            log.exception("%s crashed", job.name)
            return False
        finally:
            with self._lock:
                self._running.discard(job.name)

    def _run_as_workflow(self, job: Job, reason: str | None, slot: datetime | None) -> str | None:
        ex = self.workflows.run_job(job.name, slot, reason)
        if ex["status"] == "DUPLICATE":
            log.info("%s: slot %s already ran, skipped", job.name, slot)
            return None
        if ex["status"] != "COMPLETED":
            node = ex.get("error_node") or "workflow"
            raise JobFailed(f"workflow node {node}", (ex.get("error") or "failed") + f" (execution {ex['id']})")
        return (ex.get("result") or {}).get("summary") or "done"

    def _failed(self, job: Job, run_id: str, step: str, message: str, day: str) -> None:
        self.store.record(job.name, False, f"{step}: {message}", day)
        alerted = False
        if job.realert_after_minutes and self._alerted_recently(job, step):
            self.store.record_failure(run_id, job.name, step, message, False)
            log.error("%s failed at %s (alerted recently, not again): %s", job.name, step, message)
            return
        if not job.quiet_failures and self.switches.get("error_catcher", True):
            problems = error_catcher(self.ctx, job.title, step, message, run_id)
            alerted = len(problems) < 2
            for p in problems:
                log.error("Error catcher couldn't deliver: %s", p)
        self.store.record_failure(run_id, job.name, step, message, alerted)
        log.error("%s failed at %s: %s", job.name, step, message)

    def _alerted_recently(self, job: Job, step: str) -> bool:
        """A failure of this job at this step was alerted within its realert window (it keeps failing)."""
        cutoff = datetime.now(ZoneInfo("UTC")) - timedelta(minutes=job.realert_after_minutes or 0)
        ok_at = (self.store.states().get(job.name) or {}).get("last_success_at")
        for f in self.store.recent_failures(200):
            if f["job"] == job.name and f["step"] == step[:200] and f["alerted"]:
                at = datetime.fromisoformat(f["at"])
                # a success since then starts a new failure: that one is alerted straight away
                return at >= cutoff and not (ok_at and datetime.fromisoformat(ok_at) >= at)
        return False

    def plan(self) -> dict[str, datetime]:
        now = self.now()
        return {job.name: next_run(job.schedule, now) for job in self.schedulable()}

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def loop(self) -> None:
        due = self.plan()
        log.info("Switch Board running: %s", ", ".join(sorted(due)) or "no jobs switched on")
        while not self._stop.is_set():
            now = self.now()
            # Pick up switches changed in the app: start new jobs, drop switched-off ones.
            wanted = {job.name: job for job in self.schedulable()}
            for name in list(due):
                if name not in wanted:
                    del due[name]
            for name, job in wanted.items():
                if name not in due:
                    due[name] = next_run(job.schedule, now)
            for name, when in list(due.items()):
                if when <= now:
                    job = BY_NAME[name]
                    threading.Thread(target=self.run_job, args=(job,), kwargs={"slot": when}, name=name, daemon=True).start()
                    due[name] = next_run(job.schedule, now)
            wait = min((w - self.now()).total_seconds() for w in due.values()) if due else 60
            self._wake.wait(max(0.2, min(wait, 30)))
            self._wake.clear()
