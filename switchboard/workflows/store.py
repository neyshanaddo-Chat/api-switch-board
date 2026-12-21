"""Workflow definitions and execution history, in Switch Board's own SQLite store.

Saved versions are never edited. Every run is one execution with one node-run row per attempt.
An idempotency key per run (for schedules: the workflow and its time slot) is unique, so a restart
or a repeated request can't run the same slot twice. Nothing here touches the AI-TOS database.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

KEEP_EXECUTIONS_DAYS = 30
MAX_STORED = 4000
STATUSES = ("QUEUED", "RUNNING", "WAITING", "COMPLETED", "FAILED", "CANCELLED")
RUNNER_MODES = ("classic", "workflow")

_SECRETS = [
    re.compile(r"https://(?:discord|discordapp)\.com/api/webhooks/\S+"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]+"),
    re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}"),
]


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def scrub(value: Any, limit: int = MAX_STORED) -> str:
    """JSON for storage: secrets masked, long values cut."""
    text = json.dumps(value, default=str, ensure_ascii=False)
    for pattern in _SECRETS:
        text = pattern.sub("[hidden]", text)
    return text if len(text) <= limit else text[:limit] + '..."(cut)"'


def _load(text: str | None) -> Any:
    if text is None:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


class VersionConflict(Exception):
    pass


class WorkflowStore:
    def __init__(self, path: Path | str) -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock, self._db:
            if str(path) != ":memory:":
                self._db.execute("PRAGMA journal_mode=WAL")
            self._db.executescript("""
                CREATE TABLE IF NOT EXISTS workflows (
                    id TEXT PRIMARY KEY, project_id TEXT NOT NULL, name TEXT NOT NULL, description TEXT,
                    latest_version INTEGER NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS workflow_versions (
                    workflow_id TEXT NOT NULL, version INTEGER NOT NULL, definition TEXT NOT NULL,
                    saved_by TEXT NOT NULL, saved_at TEXT NOT NULL,
                    PRIMARY KEY (workflow_id, version)
                );
                CREATE TABLE IF NOT EXISTS executions (
                    id TEXT PRIMARY KEY, workflow_id TEXT NOT NULL, version INTEGER NOT NULL,
                    status TEXT NOT NULL, trigger TEXT NOT NULL, idempotency_key TEXT NOT NULL UNIQUE,
                    dry INTEGER NOT NULL DEFAULT 0, current_node TEXT, inputs TEXT, result TEXT,
                    error_node TEXT, error TEXT, queued_at TEXT NOT NULL, started_at TEXT, finished_at TEXT,
                    duration_ms INTEGER
                );
                CREATE INDEX IF NOT EXISTS executions_wf ON executions (workflow_id, queued_at);
                CREATE INDEX IF NOT EXISTS executions_status ON executions (status);
                CREATE TABLE IF NOT EXISTS node_runs (
                    execution_id TEXT NOT NULL, seq INTEGER NOT NULL, node_id TEXT NOT NULL, node_type TEXT NOT NULL,
                    attempt INTEGER NOT NULL, status TEXT NOT NULL, inputs TEXT, outputs TEXT, error TEXT,
                    started_at TEXT NOT NULL, finished_at TEXT, duration_ms INTEGER,
                    PRIMARY KEY (execution_id, seq)
                );
                -- Which runner each existing job uses: its classic Python function, or its workflow. Never both.
                CREATE TABLE IF NOT EXISTS job_runner (
                    job TEXT PRIMARY KEY, mode TEXT NOT NULL, workflow_id TEXT, changed_at TEXT NOT NULL, source TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS job_runner_log (
                    at TEXT NOT NULL, job TEXT NOT NULL, mode TEXT NOT NULL, workflow_id TEXT, source TEXT NOT NULL
                );
            """)

    # ---- definitions ----
    def save_version(self, defn: dict, saved_by: str) -> bool:
        """Store a definition as its version. Returns False if that exact version is already stored.

        A different definition under an existing version number is refused: versions never change.
        """
        body = json.dumps(defn, sort_keys=True)
        wid, version, now = defn["id"], defn["version"], now_iso()
        with self._lock, self._db:
            row = self._db.execute("SELECT definition FROM workflow_versions WHERE workflow_id = ? AND version = ?",
                                   (wid, version)).fetchone()
            if row is not None:
                if json.loads(row["definition"]) == json.loads(body):
                    return False
                raise VersionConflict(f"{wid} version {version} is already saved with different content; save a new version.")
            self._db.execute("INSERT INTO workflow_versions VALUES (?, ?, ?, ?, ?)", (wid, version, body, saved_by, now))
            self._db.execute("""INSERT INTO workflows VALUES (?, ?, ?, ?, ?, ?, ?)
                                ON CONFLICT(id) DO UPDATE SET project_id = excluded.project_id, name = excluded.name,
                                  description = excluded.description,
                                  latest_version = MAX(workflows.latest_version, excluded.latest_version),
                                  updated_at = excluded.updated_at""",
                             (wid, defn["project_id"], defn["name"], defn.get("description"), version, now, now))
        return True

    def get(self, workflow_id: str, version: int | None = None) -> dict | None:
        with self._lock:
            if version is None:
                row = self._db.execute("""SELECT v.definition FROM workflow_versions v JOIN workflows w ON w.id = v.workflow_id
                                          WHERE w.id = ? AND v.version = w.latest_version""", (workflow_id,)).fetchone()
            else:
                row = self._db.execute("SELECT definition FROM workflow_versions WHERE workflow_id = ? AND version = ?",
                                       (workflow_id, version)).fetchone()
        return json.loads(row["definition"]) if row else None

    def versions(self, workflow_id: str) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT version, saved_by, saved_at FROM workflow_versions WHERE workflow_id = ? "
                                    "ORDER BY version DESC", (workflow_id,)).fetchall()
        return [dict(r) for r in rows]

    def list(self, project_id: str | None = None) -> list[dict]:
        with self._lock:
            sql = "SELECT * FROM workflows" + (" WHERE project_id = ?" if project_id else "") + " ORDER BY name"
            rows = self._db.execute(sql, (project_id,) if project_id else ()).fetchall()
        return [dict(r) for r in rows]

    # ---- executions ----
    def start_execution(self, exec_id: str, workflow_id: str, version: int, trigger: str, key: str,
                        inputs: Any, dry: bool) -> bool:
        """Record a new execution as RUNNING. False if this idempotency key already ran (nothing recorded)."""
        now = now_iso()
        try:
            with self._lock, self._db:
                self._db.execute("""INSERT INTO executions (id, workflow_id, version, status, trigger, idempotency_key, dry,
                                    inputs, queued_at, started_at) VALUES (?, ?, ?, 'RUNNING', ?, ?, ?, ?, ?, ?)""",
                                 (exec_id, workflow_id, version, trigger[:200], key[:300], int(dry), scrub(inputs), now, now))
        except sqlite3.IntegrityError:
            return False
        return True

    def set_current(self, exec_id: str, node_id: str) -> None:
        with self._lock, self._db:
            self._db.execute("UPDATE executions SET current_node = ? WHERE id = ?", (node_id, exec_id))

    def finish_execution(self, exec_id: str, status: str, result: Any = None, error_node: str | None = None,
                         error: str | None = None) -> None:
        assert status in STATUSES
        now = now_iso()
        with self._lock, self._db:
            row = self._db.execute("SELECT started_at FROM executions WHERE id = ?", (exec_id,)).fetchone()
            dur = _ms(row["started_at"], now) if row and row["started_at"] else None
            self._db.execute("""UPDATE executions SET status = ?, result = ?, error_node = ?, error = ?, finished_at = ?,
                                duration_ms = ?, current_node = NULL WHERE id = ?""",
                             (status, scrub(result) if result is not None else None, error_node,
                              (error or "")[:2000] or None, now, dur, exec_id))
            cutoff = (datetime.now(timezone.utc) - timedelta(days=KEEP_EXECUTIONS_DAYS)).isoformat()
            old = [r["id"] for r in self._db.execute(
                "SELECT id FROM executions WHERE finished_at IS NOT NULL AND finished_at < ?", (cutoff,))]
            for oid in old:
                self._db.execute("DELETE FROM node_runs WHERE execution_id = ?", (oid,))
                self._db.execute("DELETE FROM executions WHERE id = ?", (oid,))

    def add_node_run(self, exec_id: str, node_id: str, node_type: str, attempt: int, status: str, inputs: Any,
                     outputs: Any, error: str | None, started_at: str) -> None:
        now = now_iso()
        with self._lock, self._db:
            seq = self._db.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM node_runs WHERE execution_id = ?",
                                   (exec_id,)).fetchone()[0]
            self._db.execute("INSERT INTO node_runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                             (exec_id, seq, node_id, node_type, attempt, status, scrub(inputs), scrub(outputs),
                              (error or "")[:2000] or None, started_at, now, _ms(started_at, now)))

    def executions(self, workflow_id: str | None = None, status: str | None = None, limit: int = 50) -> list[dict]:
        where, args = [], []
        if workflow_id:
            where.append("workflow_id = ?"); args.append(workflow_id)
        if status:
            where.append("status = ?"); args.append(status)
        sql = "SELECT * FROM executions" + (" WHERE " + " AND ".join(where) if where else "") + \
              " ORDER BY queued_at DESC LIMIT ?"
        with self._lock:
            rows = self._db.execute(sql, (*args, max(1, min(limit, 200)))).fetchall()
        return [_exec_row(r) for r in rows]

    def execution(self, exec_id: str) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM executions WHERE id = ?", (exec_id,)).fetchone()
            if row is None:
                return None
            runs = self._db.execute("SELECT * FROM node_runs WHERE execution_id = ? ORDER BY seq", (exec_id,)).fetchall()
        out = _exec_row(row)
        out["nodes"] = [{k: (_load(r[k]) if k in ("inputs", "outputs") else r[k]) for k in r.keys() if k != "execution_id"}
                        for r in runs]
        return out

    def recover_interrupted(self) -> list[dict]:
        """After a restart: executions left RUNNING or QUEUED are marked FAILED, never silently re-run."""
        with self._lock:
            rows = self._db.execute("SELECT * FROM executions WHERE status IN ('RUNNING', 'QUEUED')").fetchall()
        stuck = [_exec_row(r) for r in rows]
        for e in stuck:
            self.finish_execution(e["id"], "FAILED", error_node=e.get("current_node"),
                                  error="Interrupted by a Switch Board restart; not re-run automatically.")
        return stuck

    # ---- which runner each job uses ----
    def runner(self, job: str) -> tuple[str, str | None]:
        with self._lock:
            row = self._db.execute("SELECT mode, workflow_id FROM job_runner WHERE job = ?", (job,)).fetchone()
        return (row["mode"], row["workflow_id"]) if row else ("classic", None)

    def runners(self) -> dict[str, dict]:
        with self._lock:
            return {r["job"]: {"mode": r["mode"], "workflow_id": r["workflow_id"], "changed_at": r["changed_at"]}
                    for r in self._db.execute("SELECT * FROM job_runner")}

    def set_runner(self, job: str, mode: str, workflow_id: str | None, source: str) -> str:
        assert mode in RUNNER_MODES
        now = now_iso()
        with self._lock, self._db:
            self._db.execute("INSERT OR REPLACE INTO job_runner VALUES (?, ?, ?, ?, ?)", (job, mode, workflow_id, now, source))
            self._db.execute("INSERT INTO job_runner_log VALUES (?, ?, ?, ?, ?)", (now, job, mode, workflow_id, source))
        return now


def _ms(start: str, end: str) -> int | None:
    try:
        return int((datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds() * 1000)
    except ValueError:
        return None


def _exec_row(r: sqlite3.Row) -> dict:
    d = dict(r)
    d["dry"] = bool(d["dry"])
    d["inputs"] = _load(d["inputs"])
    d["result"] = _load(d["result"])
    return d
