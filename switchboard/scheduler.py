"""Runs each switched-on job on time, in Perth time, one copy of a job at a time."""

from __future__ import annotations

import logging
import threading
import time
import uuid
from datetime import datetime, timedelta
from typing import Callable
from zoneinfo import ZoneInfo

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

    def run_job(self, job: Job, reason: str | None = None) -> bool:
        """Run one job now. Returns True if it succeeded. Never raises."""
        with self._lock:
            if job.name in self._running:
                log.warning("%s is still running from last time; skipped this turn", job.name)
                return False
            self._running.add(job.name)
        day = self.now().date().isoformat()
        run_id = uuid.uuid4().hex
        try:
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

    def _failed(self, job: Job, run_id: str, step: str, message: str, day: str) -> None:
        self.store.record(job.name, False, f"{step}: {message}", day)
        alerted = False
        if not job.quiet_failures and self.switches.get("error_catcher", True):
            problems = error_catcher(self.ctx, job.title, step, message, run_id)
            alerted = len(problems) < 2
            for p in problems:
                log.error("Error catcher couldn't deliver: %s", p)
        self.store.record_failure(run_id, job.name, step, message, alerted)
        log.error("%s failed at %s: %s", job.name, step, message)

    def plan(self) -> dict[str, datetime]:
        now = self.now()
        return {job.name: next_run(job.schedule, now) for job in self.schedulable()}

    def stop(self) -> None:
        self._stop.set()

    def loop(self) -> None:
        due = self.plan()
        log.info("Switch Board running: %s", ", ".join(sorted(due)) or "no jobs switched on")
        while not self._stop.is_set():
            now = self.now()
            for name, when in list(due.items()):
                if when <= now:
                    job = BY_NAME[name]
                    threading.Thread(target=self.run_job, args=(job,), name=name, daemon=True).start()
                    due[name] = next_run(job.schedule, now)
            wait = min((w - self.now()).total_seconds() for w in due.values()) if due else 60
            self._stop.wait(max(0.2, min(wait, 30)))
