"""Read-only status for the Switch Board app (step 2).

GET /livez        -> {"ok": true}
GET /v1/status    -> every job: on/off, schedule, next run, last run, failures
It publishes no port: only containers on the same private network can reach it.
Nothing here can switch a job on or off.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from .jobs import JOBS
from .scheduler import Runner, next_run


def snapshot(runner: Runner) -> dict[str, Any]:
    states = runner.store.states()
    now = runner.now()
    jobs = []
    for job in JOBS:
        on = runner.switches.get(job.name, False)
        st = states.get(job.name, {})
        jobs.append({
            "name": job.name,
            "title": job.title,
            "about": job.about,
            "on": on,
            "built": job.built,
            "schedule": job.schedule.describe() if job.schedule else "When another job fails",
            "next_run": next_run(job.schedule, now).isoformat() if on and job.schedule and job.run else None,
            "last_run_at": st.get("last_run_at"),
            "last_status": st.get("last_status"),
            "last_summary": st.get("last_summary"),
            "last_success_at": st.get("last_success_at"),
            "last_failure_at": st.get("last_failure_at"),
            "runs_today": st.get("runs_today", 0) if st.get("day") == now.date().isoformat() else 0,
            "failures_today": st.get("failures_today", 0) if st.get("day") == now.date().isoformat() else 0,
        })
    return {
        "runner": "switchboard",
        "started_at": runner.started_at.isoformat(),
        "now": now.isoformat(),
        "timezone": str(runner.tz),
        "discord": {"main": runner.ctx.discord.configured, "agents": runner.ctx.agents_discord.configured},
        "email": runner.ctx.mailer.configured,
        "openai": bool(runner.ctx.openai and runner.ctx.openai.configured),
        "triggers": runner.triggers,
        "drill": runner.ctx.drill,
        "jobs": jobs,
        "recent_failures": runner.store.recent_failures(20),
    }


def make_server(runner: Runner, host: str, port: int) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        server_version = "switchboard"
        sys_version = ""

        def log_message(self, fmt: str, *args) -> None:  # quiet: the app polls this
            pass

        def _send(self, status: int, payload: Any) -> None:
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0].rstrip("/")
            if path == "/livez":
                return self._send(200, {"ok": True})
            if path == "/v1/status":
                return self._send(200, snapshot(runner))
            return self._send(404, {"error": "Not found"})

        def do_POST(self) -> None:
            self._send(405, {"error": "Read-only. Switches arrive with owner sign-in in step 2."})

        do_PUT = do_PATCH = do_DELETE = do_POST

    return ThreadingHTTPServer((host, port), Handler)


def serve_in_background(server: ThreadingHTTPServer) -> threading.Thread:
    t = threading.Thread(target=server.serve_forever, name="status", daemon=True)
    t.start()
    return t
