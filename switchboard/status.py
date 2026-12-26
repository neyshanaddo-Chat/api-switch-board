"""Status, switches and the phone app, for AI-TOS's Caddy to pass on over Tailscale.

GET  /livez                       -> {"ok": true}
GET  /v1/status                   -> every job: on/off, schedule, next run, last run, failures
GET  /switchboard/...             -> the phone app's files (app/)
GET  /switchboard/api/status      -> same as /v1/status
POST /switchboard/api/switches    -> {"job": "...", "on": true|false}: the owner switches one job

It publishes no port: only containers on the same private network can reach it. A switch
needs the app key (SWITCHBOARD_APP_KEY), which only AI-TOS's Caddy adds, so the phone never
holds it. Switches only change which jobs run; no job can trade with real money (L).
"""

from __future__ import annotations

import hmac
import json
import mimetypes
import os
import re
import threading
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from .jobs import BY_NAME, JOBS, PROJECTS
from .workflows.model import node_catalog, validate
from .workflows.runner import MAX_DEFINITION_BYTES, SaveRefused
from .workflows.store import STATUSES
from .scheduler import Runner, SwitchRefused, next_run

APP_DIR = Path(__file__).resolve().parent.parent / "app"
APP_PREFIX = "/switchboard"
# The one other write: save an edited workflow as its next version (Edit Mode). Same app key as switches.
SAVE_RE = re.compile(r"^" + APP_PREFIX + r"/api/workflows/([a-z0-9][a-z0-9_\-]{0,63})/versions$")
MIN_APP_KEY = 32
TYPES = {".webmanifest": "application/manifest+json", ".js": "text/javascript", ".json": "application/json",
         ".html": "text/html; charset=utf-8", ".png": "image/png", ".svg": "image/svg+xml",
         ".css": "text/css; charset=utf-8"}


def snapshot(runner: Runner) -> dict[str, Any]:
    states = runner.store.states()
    now = runner.now()
    jobs = []
    overrides = runner.store.switch_overrides()
    for job in JOBS:
        on = runner.switches.get(job.name, False)
        st = states.get(job.name, {})
        jobs.append({
            "name": job.name,
            "project": job.project,
            "title": job.title,
            "about": job.about,
            "on": on,
            "built": job.built,
            "switchable": runner.switchable(job.name) is None,
            "why_not": runner.switchable(job.name),
            "set_in": "app" if job.name in overrides else "jobs.json",
            "runner": runner.workflows.mode(job.name) if runner.workflows else "classic",
            "workflow_id": runner.workflows.workflow_for(job.name) if runner.workflows else None,
            "schedule": job.schedule.describe() if job.schedule else (
                "When another job fails" if job.name == "error_catcher" else "Run by hand"),
            "next_run": next_run(job.schedule, now).isoformat() if on and job.schedule and job.run else None,
            "last_run_at": st.get("last_run_at"),
            "last_status": st.get("last_status"),
            "last_summary": st.get("last_summary"),
            "last_success_at": st.get("last_success_at"),
            "last_failure_at": st.get("last_failure_at"),
            "runs_today": st.get("runs_today", 0) if st.get("day") == now.date().isoformat() else 0,
            "failures_today": st.get("failures_today", 0) if st.get("day") == now.date().isoformat() else 0,
        })
    projects, repo_error = _projects(runner, jobs)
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
        "projects": projects,
        "repos_error": repo_error,
        "jobs": jobs,
        "recent_failures": runner.store.recent_failures(20),
        "switch_log": runner.store.switch_log(20),
        "can_switch": bool(app_key()),
    }


def _projects(runner: Runner, jobs: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], str | None]:
    """Every GitHub repo is a project; projects with jobs here come first.

    A project in PROJECTS matches its repo by name (AI-TOS <-> ai-tos). Repos with no jobs
    still show, so you can pick any project; they just have nothing to switch yet."""
    repo_list = getattr(runner, "repos", None)
    repos, error = repo_list.current() if repo_list else ([], None)
    by_id: dict[str, dict[str, Any]] = {}
    for project in PROJECTS:
        by_id[project.id] = {"id": project.id, "name": project.name, "about": project.about,
                             "url": None, "private": None, "pushed_at": None}
    for repo in repos:
        pid = repo["name"].lower()
        entry = by_id.setdefault(pid, {"id": pid, "name": repo["name"], "about": repo["about"]})
        entry.update({"url": repo["url"], "private": repo["private"], "pushed_at": repo["pushed_at"]})
        if not entry.get("about"):
            entry["about"] = repo["about"]
    out = []
    for entry in by_id.values():
        mine = [j for j in jobs if j["project"] == entry["id"]]
        entry.update({
            "jobs": len(mine),
            "on": sum(1 for j in mine if j["on"]),
            "failures_today": sum(j["failures_today"] for j in mine),
            "last_failed": [j["title"] for j in mine if j["on"] and j["last_status"] == "failed"],
        })
        out.append(entry)
    # Projects with jobs first, then the other repos, most recently worked on first.
    with_jobs = sorted((p for p in out if p["jobs"]), key=lambda p: p["name"].lower())
    without = sorted((p for p in out if not p["jobs"]), key=lambda p: p["pushed_at"] or "", reverse=True)
    return with_jobs + without, error


def workflow_read(runner: Runner, route: str, query: str) -> tuple[int, Any] | None:
    """Read-only workflow routes for the app's canvas. None = not a workflow route."""
    from urllib.parse import parse_qs
    wf = runner.workflows
    parts = [p for p in route.split("/") if p]
    q = {k: v[0] for k, v in parse_qs(query).items()}
    if parts == ["node-types"]:
        return 200, {"node_types": node_catalog()}
    if not parts or parts[0] not in ("workflows", "executions"):
        return None
    if wf is None:
        return 503, {"error": "Workflows aren't running on this server."}
    store = wf.store
    if parts == ["workflows"]:
        runners = store.runners()
        items = []
        for w in store.list(q.get("project")):
            last = store.executions(w["id"], limit=1)
            items.append(w | {"jobs": [j for j, r in runners.items() if r["workflow_id"] == w["id"] and r["mode"] == "workflow"],
                              "replaces_job": next((j for j in BY_NAME if wf.workflow_for(j) == w["id"]), None),
                              "last_execution": last[0] if last else None})
        return 200, {"workflows": items}
    if len(parts) == 2 and parts[0] == "workflows":
        version = q.get("version")
        defn = store.get(parts[1], int(version) if version and version.isdigit() else None)
        if defn is None:
            return 404, {"error": "No such workflow."}
        last = store.executions(parts[1], limit=1)
        detail = store.execution(last[0]["id"]) if last else None
        node_status = {}
        for n in (detail or {}).get("nodes", []):
            node_status[n["node_id"]] = {"status": n["status"], "duration_ms": n["duration_ms"],
                                         "finished_at": n["finished_at"], "error": n["error"]}
        job = defn.get("replaces_job")
        return 200, {"definition": defn, "versions": store.versions(parts[1]),
                     "runs_job": job if job and wf.mode(job) == "workflow" else None,
                     "last_execution": {k: v for k, v in (detail or {}).items() if k != "nodes"} or None,
                     "node_status": node_status, "problems": validate(defn, for_activation=True)}
    if parts == ["executions"]:
        status = q.get("status")
        limit = q.get("limit", "50")
        return 200, {"executions": store.executions(q.get("workflow"), status if status in STATUSES else None,
                                                    int(limit) if limit.isdigit() else 50)}
    if len(parts) == 2 and parts[0] == "executions":
        ex = store.execution(parts[1])
        return (200, ex) if ex else (404, {"error": "No such execution."})
    return 404, {"error": "Not found"}


def content_length(headers) -> int:
    """The request's Content-Length, or -1 when it is missing or not a number."""
    try:
        return int(headers.get("Content-Length") or -1)
    except ValueError:
        return -1


def app_key() -> str | None:
    key = (os.environ.get("SWITCHBOARD_APP_KEY") or "").strip()
    return key if len(key) >= MIN_APP_KEY else None


def make_server(runner: Runner, host: str, port: int, app_dir: Path = APP_DIR) -> ThreadingHTTPServer:
    app_root = app_dir.resolve()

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

        def _file(self, rel: str) -> None:
            target = (app_root / (rel or "index.html")).resolve()
            if app_root not in target.parents or not target.is_file():
                return self._send(404, {"error": "Not found"})
            body = target.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", TYPES.get(target.suffix) or mimetypes.guess_type(target.name)[0]
                             or "application/octet-stream")
            fresh = target.name in ("index.html", "sw.js", "version.json")
            self.send_header("Cache-Control", "no-cache" if fresh else "public, max-age=300")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            raw = self.path.split("?", 1)[0]
            path = raw.rstrip("/")
            if path == "/livez":
                return self._send(200, {"ok": True})
            if path in ("/v1/status", APP_PREFIX + "/api/status"):
                return self._send(200, snapshot(runner))
            if path.startswith(APP_PREFIX + "/api/") and path != APP_PREFIX + "/api/switches":
                found = workflow_read(runner, path[len(APP_PREFIX) + 5:], self.path.split("?", 1)[1] if "?" in self.path else "")
                if found is not None:
                    return self._send(*found)
            if path == APP_PREFIX and not raw.endswith("/"):
                self.send_response(308)
                self.send_header("Location", APP_PREFIX + "/")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return None
            if raw.startswith(APP_PREFIX + "/") and "/api/" not in raw:
                return self._file(raw[len(APP_PREFIX) + 1:])
            return self._send(404, {"error": "Not found"})

        def _save_workflow(self, workflow_id: str) -> None:
            if runner.workflows is None:
                return self._send(503, {"error": "Workflows aren't running on this server."})
            size = content_length(self.headers)
            if size <= 0 or size > MAX_DEFINITION_BYTES + 1024:
                return self._send(413, {"error": "Too big."})
            try:
                body = json.loads(self.rfile.read(size))
                if not isinstance(body, dict):
                    raise ValueError
            except ValueError:
                return self._send(400, {"error": 'Send {"base_version": <n>, "definition": {...}}.'})
            try:
                return self._send(200, runner.workflows.save_version(workflow_id, body.get("definition"),
                                                                     body.get("base_version"), "app"))
            except SaveRefused as exc:
                return self._send(409 if exc.conflict else 400, {"error": str(exc), "problems": exc.problems})

        def do_POST(self) -> None:
            path = self.path.split("?", 1)[0].rstrip("/")
            save = SAVE_RE.match(path)
            if path != APP_PREFIX + "/api/switches" and not save:
                return self._send(405, {"error": "Only switches and workflow versions can be changed here."})
            key = app_key()
            if not key:
                return self._send(403, {"error": "Switching from the app isn't set up on the server (SWITCHBOARD_APP_KEY)."})
            if not hmac.compare_digest((self.headers.get("X-Switch-Key") or "").encode(), key.encode()):
                return self._send(403, {"error": "Not allowed."})
            if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                return self._send(415, {"error": "Send JSON."})
            if save:
                return self._save_workflow(save.group(1))
            size = content_length(self.headers)
            if size <= 0 or size > 1024:
                return self._send(413, {"error": "Too big."})
            try:
                body = json.loads(self.rfile.read(size))
                name, on = body["job"], body["on"]
                if not isinstance(name, str) or not isinstance(on, bool):
                    raise ValueError
            except (ValueError, KeyError, TypeError):
                return self._send(400, {"error": 'Send {"job": "<name>", "on": true or false}.'})
            try:
                return self._send(200, runner.set_switch(name, on, "app"))
            except SwitchRefused as exc:
                return self._send(409, {"error": str(exc)})

        def do_PUT(self) -> None:
            self._send(405, {"error": "Not allowed."})

        do_PATCH = do_DELETE = do_PUT

    return ThreadingHTTPServer((host, port), Handler)


def serve_in_background(server: ThreadingHTTPServer) -> threading.Thread:
    t = threading.Thread(target=server.serve_forever, name="status", daemon=True)
    t.start()
    return t
