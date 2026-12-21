"""Switch Board runner.

    python -m switchboard                 run every switched-on job on schedule
    python -m switchboard check           check the AI-TOS API key and say which Discord/email is set up (sends nothing)
    python -m switchboard check --discord also send one test message to each Discord webhook
    python -m switchboard once JOB        run one job now, even if it's switched off (for testing)
    python -m switchboard workflow list                  workflows, versions and which runner each job uses
    python -m switchboard workflow show ID               one workflow's definition (JSON)
    python -m switchboard workflow run ID [--dry]        run a workflow now (--dry calls nothing outside)
    python -m switchboard workflow use JOB workflow|classic
                                                         move a job to its workflow, or back (never both)
    python -m switchboard workflow executions [ID]       recent executions
"""

from __future__ import annotations

import logging
import signal
import sys

from .clients import AitosApi, CallFailed, Discord, Mailer, OpenAI
from .config import ConfigError, load_extras, load_settings, load_switches
from .jobs import BY_NAME, Context, error_catcher
from .scheduler import Runner
from .github import RepoList
from .status import make_server, serve_in_background
from .store import Store
from .workflows.runner import RunnerRefused, Workflows
from .workflows.store import WorkflowStore


class _InlineTimer:
    """Runs a triggered job at once in this thread (delayed follow-ups are skipped in a one-off command)."""

    def __init__(self, delay, fn, args=(), kwargs=None):
        self.delay, self.fn, self.args, self.kwargs, self.daemon = delay, fn, args, kwargs or {}, True

    def start(self):
        if self.delay == 0:
            self.fn(*self.args, **self.kwargs)


def build(settings) -> tuple[Context, Store]:
    ctx = Context(
        api=AitosApi(settings.api_url, settings.api_token),
        discord=Discord(settings.discord_webhook, "AI-TOS Discord"),
        agents_discord=Discord(settings.agents_discord_webhook, "AI-TOS Agents Discord"),
        mailer=Mailer(settings.smtp_host, settings.smtp_port, settings.smtp_user, settings.smtp_password),
        mail_from=settings.smtp_from,
        openai=OpenAI(settings.openai_key),
    )
    return ctx, Store(settings.data_dir / "switchboard.db")


def build_workflows(ctx: Context, settings) -> Workflows:
    wf = Workflows(ctx, WorkflowStore(settings.data_dir / "workflows.db"))
    added = wf.seed()
    if added:
        logging.info("Workflow definitions stored: %s", ", ".join(added))
    return wf


def workflow_command(ctx: Context, wf: Workflows, argv: list[str]) -> int:
    import json
    sub = argv[1] if len(argv) > 1 else ""
    if sub == "list":
        runners = wf.store.runners()
        for w in wf.store.list():
            jobs = [j for j, r in runners.items() if r["workflow_id"] == w["id"]]
            print(f"{w['id']}  v{w['latest_version']}  {w['name']}  (project {w['project_id']})"
                  + (f"  runs job: {', '.join(jobs)}" if jobs else ""))
        for job in sorted(BY_NAME):
            if wf.workflow_for(job):
                print(f"job {job}: runs as {wf.mode(job)}")
        return 0
    if sub == "show" and len(argv) > 2:
        defn = wf.store.get(argv[2])
        print(json.dumps(defn, indent=2) if defn else f"No workflow {argv[2]}")
        return 0 if defn else 1
    if sub == "run" and len(argv) > 2:
        defn = wf.store.get(argv[2])
        if not defn:
            print(f"No workflow {argv[2]}")
            return 1
        ex = wf.engine.run(defn, "manual (command line)", dry="--dry" in argv)
        for n in ex.get("nodes", []):
            print(f"  {n['node_id']:<12} {n['status']:<10} {n['duration_ms']} ms" + (f"  {n['error']}" if n["error"] else ""))
        print(f"{ex['status']}: {(ex.get('result') or {}).get('summary') or ex.get('error')} (execution {ex['id']})")
        return 0 if ex["status"] == "COMPLETED" else 1
    if sub == "use" and len(argv) > 3:
        job, mode = argv[2], argv[3]
        if job not in BY_NAME:
            print(f"No job {job}")
            return 2
        try:
            wf.use(job, mode, "command line")
        except RunnerRefused as exc:
            print(f"Not changed: {exc}")
            return 1
        text = (f"**Switch Board: {BY_NAME[job].title} now runs as its workflow** ({wf.workflow_for(job)})."
                if mode == "workflow" else f"**Switch Board: {BY_NAME[job].title} now runs as its classic job.**")
        try:
            ctx.discord.send(text)
        except CallFailed as exc:
            print(f"(Couldn't tell Discord: {exc})")
        print(f"{job}: runs as {mode} from its next run")
        return 0
    if sub == "executions":
        for e in wf.store.executions(argv[2] if len(argv) > 2 else None, limit=20):
            print(f"{e['queued_at']}  {e['workflow_id']} v{e['version']}  {e['status']:<9} {e['duration_ms']} ms  "
                  + ((e.get("result") or {}).get("summary") if isinstance(e.get("result"), dict) else "")
                  + (f"{e['error_node']}: {e['error']}" if e["error"] else ""))
        return 0
    print(__doc__)
    return 2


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
    print(f"OpenAI: {'set up' if ctx.openai and ctx.openai.configured else 'not set up (the auditor then sends AI-TOS findings as they are)'}")
    return 0 if ok else 1


def main(argv: list[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        settings = load_settings()
        switches = load_switches(settings.jobs_file, set(BY_NAME))
        drill, triggers = load_extras(settings.jobs_file)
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
    ctx.drill = drill
    # Switches the owner changed in the app win over jobs.json (refused ones are ignored with a warning).
    for name, on in store.switch_overrides().items():
        if name in BY_NAME and BY_NAME[name].built:
            switches[name] = on

    if argv[:1] == ["check"]:
        return check(ctx, "--discord" in argv)
    workflows = build_workflows(ctx, settings)
    if argv[:1] == ["workflow"]:
        return workflow_command(ctx, workflows, argv)
    if argv[:1] == ["once"]:
        # One job by hand: a triggered auditor runs straight after it, in this same command.
        runner = Runner(ctx, store, switches, settings.timezone, triggers=triggers, timer=_InlineTimer)
        runner.workflows = workflows
        if len(argv) < 2 or argv[1] not in BY_NAME or BY_NAME[argv[1]].run is None:
            print("Usage: python -m switchboard once " + "|".join(n for n, j in BY_NAME.items() if j.run))
            return 2
        if argv[1] == "price_guard_drill":
            for flag, key in (("--asset", "asset"), ("--multiplier", "multiplier"), ("--strategies", "strategies")):
                if flag in argv and argv.index(flag) + 1 < len(argv):
                    value = argv[argv.index(flag) + 1]
                    ctx.drill[key] = (value if value == "all" else [v.strip() for v in value.split(",") if v.strip()]) \
                        if key == "strategies" else (value.upper() if key == "asset" else float(value))
            print(f"Drill (P): {ctx.drill}")
        ok = runner.run_job(BY_NAME[argv[1]])
        print(f"{argv[1]}: {'ok' if ok else 'FAILED'} ({store.states().get(argv[1], {}).get('last_summary')})")
        return 0 if ok else 1

    runner = Runner(ctx, store, switches, settings.timezone, triggers=triggers)
    runner.workflows = workflows
    # Only the long-running server recovers: a one-off command must not touch the live runner's executions.
    for ex in workflows.store.recover_interrupted():
        error_catcher(ctx, f"workflow {ex['workflow_id']}", ex.get("current_node") or "restart",
                      "Interrupted by a Switch Board restart; not re-run automatically.", ex["id"])
    runner.repos = RepoList(settings.github_owner, settings.github_token)
    runner.repos.current()          # first read from GitHub starts now, in the background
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
