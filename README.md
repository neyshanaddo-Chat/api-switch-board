# API Switch Board

Runs the AI-TOS jobs in place of n8n, and (from step 2) gives you one private app to see and switch them.

**Step 1 (this code): the runner.** A small Python service on the VPS, next to AI-TOS, on its private Docker network. It calls the AI-TOS API on schedule and forwards AI-TOS's own messages to Discord, exactly as the n8n workflows did. AI-TOS still does all the work and every figure; the runner never trades, sizes or approves anything.

| Job | Switch | Schedule (Perth) |
|---|---|---|
| Price feed | **on** | every minute |
| Health check | **on** | every 5 minutes |
| Approval alerts | **on** | every 5 minutes |
| Daily check-in | **on** | 20:00 daily |
| Error catcher | **on** | when a job fails: Discord first, then the app |
| Paper trading (P) | off | every minute |
| PIN reset email | off | every minute |
| Agent traffic | off | every minute |
| Governance auditor | off (built) | 23:00 daily, and at once + 5 min later whenever the price guard refuses a price |
| Price guard drill (P) | off, run by hand | never on a schedule: `once price_guard_drill` |
| Assistant inbox | off, not built yet | every 15 minutes |

- **Phone app** ([`app/`](app/)): switch jobs on and off from your phone. Its own private address over Tailscale, `https://<tailnet host>:8444/` (served by AI-TOS's Caddy), so it installs as its own app with its own PIN. In a browser tab it only shows Download. After the PIN you first choose a project (every GitHub repo of `GITHUB_OWNER` is a project, read about hourly by `switchboard/github.py`; private repos need the optional read-only `GITHUB_TOKEN`; each job belongs to one project in `switchboard/jobs.py`), and then see only that project's jobs and activity. Each switch is confirmed, then logged in the app, Discord and AI-TOS. Setup: runbook section P.
- [`jobs.json`](jobs.json) sets which jobs are on at first deploy; a switch made in the app wins for that job.
- Keys and webhook addresses live only in `deploy/switchboard.env` on the VPS. Never in this repo, never in a chat.
- **Price guard drill**: sends AI-TOS one deliberately wrong price (latest real price × `drill.multiplier`) for one strategy, several, or `"all"`, paper (P) only. AI-TOS should refuse it and pause those strategies' paper runs; the fake price is never saved and the real jobs keep running. Every refused price (drill or real) triggers the Governance auditor, and AI-TOS labels it DRILL, FALSE PRICE, REAL MOVE or CHECKING. Needs AI-TOS PR 57 (CP23).
- Port 8200, inside the private network only: the app's files, `GET /switchboard/api/status`, `POST /switchboard/api/switches` and `POST /switchboard/api/workflows/{id}/versions` (both need the app key, which only Caddy adds). Caddy maps the app's address (`/`, `/api/...`) onto these.

Deploy and cut-over steps: [docs/RUNBOOK.md](docs/RUNBOOK.md).

```bash
python -m switchboard                  # run on schedule
python -m switchboard check --discord  # check the AI-TOS key and send one Discord test message
python -m switchboard once health_check  # run one job now
python -m switchboard once price_guard_drill --strategies "Trend v1"   # drill one strategy (or "Trend v1,Other v2", or all)
python -m pytest -q                    # tests (stand-in AI-TOS API and Discord, no network)
```
