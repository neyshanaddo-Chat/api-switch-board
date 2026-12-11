"""Run history, kept small: the latest run of each job, and every failure (30 days).

Successful every-minute runs are not stored one by one, as in n8n.
"""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

KEEP_FAILURES_DAYS = 30


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: Path | str) -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock, self._db:
            self._db.executescript("""
                CREATE TABLE IF NOT EXISTS job_state (
                    job TEXT PRIMARY KEY,
                    last_run_at TEXT, last_status TEXT, last_summary TEXT,
                    last_success_at TEXT, last_failure_at TEXT,
                    runs_today INTEGER NOT NULL DEFAULT 0, failures_today INTEGER NOT NULL DEFAULT 0,
                    day TEXT
                );
                CREATE TABLE IF NOT EXISTS failures (
                    run_id TEXT PRIMARY KEY, job TEXT NOT NULL, at TEXT NOT NULL,
                    step TEXT NOT NULL, message TEXT NOT NULL, alerted INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS failures_at ON failures (at);
                -- Switches the owner changed in the app. They win over jobs.json for that job.
                CREATE TABLE IF NOT EXISTS switches (
                    job TEXT PRIMARY KEY, is_on INTEGER NOT NULL, changed_at TEXT NOT NULL, source TEXT NOT NULL
                );
                -- Every change, kept for good (an audit trail).
                CREATE TABLE IF NOT EXISTS switch_log (
                    at TEXT NOT NULL, job TEXT NOT NULL, is_on INTEGER NOT NULL, source TEXT NOT NULL
                );
            """)

    def record(self, job: str, ok: bool, summary: str, day: str) -> None:
        now = _now()
        with self._lock, self._db:
            row = self._db.execute("SELECT day FROM job_state WHERE job = ?", (job,)).fetchone()
            if row is None:
                self._db.execute("INSERT INTO job_state (job, day) VALUES (?, ?)", (job, day))
            elif row["day"] != day:
                self._db.execute("UPDATE job_state SET day = ?, runs_today = 0, failures_today = 0 WHERE job = ?", (day, job))
            self._db.execute(
                f"""UPDATE job_state SET last_run_at = ?, last_status = ?, last_summary = ?,
                    runs_today = runs_today + 1,
                    {'last_success_at = ?' if ok else 'last_failure_at = ?, failures_today = failures_today + 1'}
                    WHERE job = ?""",
                (now, "ok" if ok else "failed", summary[:500], now, job),
            )

    def record_failure(self, run_id: str, job: str, step: str, message: str, alerted: bool) -> None:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=KEEP_FAILURES_DAYS)).isoformat(timespec="seconds")
        with self._lock, self._db:
            self._db.execute("INSERT OR REPLACE INTO failures VALUES (?, ?, ?, ?, ?, ?)",
                             (run_id, job, _now(), step[:200], message[:2000], int(alerted)))
            self._db.execute("DELETE FROM failures WHERE at < ?", (cutoff,))

    def states(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {r["job"]: dict(r) for r in self._db.execute("SELECT * FROM job_state")}

    def recent_failures(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM failures ORDER BY at DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) | {"alerted": bool(r["alerted"])} for r in rows]

    def set_switch(self, job: str, on: bool, source: str) -> str:
        now = _now()
        with self._lock, self._db:
            self._db.execute("INSERT OR REPLACE INTO switches VALUES (?, ?, ?, ?)", (job, int(on), now, source))
            self._db.execute("INSERT INTO switch_log VALUES (?, ?, ?, ?)", (now, job, int(on), source))
        return now

    def switch_overrides(self) -> dict[str, bool]:
        with self._lock:
            return {r["job"]: bool(r["is_on"]) for r in self._db.execute("SELECT job, is_on FROM switches")}

    def switch_log(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM switch_log ORDER BY at DESC, rowid DESC LIMIT ?", (limit,)).fetchall()
        return [{"at": r["at"], "job": r["job"], "on": bool(r["is_on"]), "source": r["source"]} for r in rows]
