# Switch Board runner: first deploy and moving the 5 live jobs off n8n

Switch Board runs the AI-TOS jobs in place of n8n. Step 1 moves the five live ones:

| Job | When (Perth) | Calls AI-TOS | Discord |
|---|---|---|---|
| Price feed | every minute | `POST /v1/market/prices/fetch` | only a refused price (price guard, from AI-TOS PR 57); a failure is quiet and Health check raises one stale-price alert |
| Health check | every 5 minutes | `POST /v1/checks/health` | each new problem |
| Approval alerts | every 5 minutes | `POST /v1/checks/approvals` | each new approval |
| Daily check-in | every day 20:00 | `POST /v1/reports/daily` | the check-in |
| Error catcher | when any job fails | `POST /v1/notifications` | Discord first, then the app |

Paper trading (P), PIN reset email and Agent traffic are built and **off**. The Governance auditor is built and **off** until you switch it on (steps G below). The Assistant inbox agent is not built in Switch Board yet and can't be switched on. `jobs.json` sets which jobs are on at first deploy; after that you switch them in the phone app (section P).

Nothing new is opened: the runner publishes no port. It joins the AI-TOS Docker network so it reaches `ai-tos-api:8100` exactly as n8n does. No database change, no firewall change.

Run every block on the VPS, signed in over SSH as you.

## D1. Get the code and find the AI-TOS network (no sudo for the clone)

```bash
cd ~/projects && (test -d api-switch-board || git clone https://github.com/neyshanaddo-Chat/api-switch-board.git) && cd api-switch-board && git fetch origin && git checkout main && git pull --ff-only && git log --oneline -1
sudo docker inspect ai-tos-api -f '{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}'
```

The second line prints the network name. If it isn't `n8n_default`, put it in `deploy/.env` as `AITOS_NETWORK=<that name>`.

If the repo is private, `git clone` asks you to sign in to GitHub: use a read-only fine-grained token for this one repo, never your password.

## D2. Make the secrets file (no keys on screen)

```bash
cd ~/projects/api-switch-board/deploy && test -f switchboard.env || (umask 077 && cp switchboard.env.example switchboard.env)
grep -q '^AITOS_API_TOKEN=.\+' switchboard.env || (umask 077 && sed -i '/^AITOS_API_TOKEN=/d' switchboard.env && grep '^AITOS_API_TOKEN=' ~/projects/AI-TOS/infrastructure/n8n/api.env >> switchboard.env)
chmod 600 switchboard.env && ls -l switchboard.env && grep -c '^AITOS_API_TOKEN=.\+' switchboard.env
nano switchboard.env
```

`ls` must show `-rw-------` and the count must be `1`. In nano, paste the **AI-TOS Discord** webhook address after `DISCORD_WEBHOOK_URL=` (Discord: the AI-TOS channel, Edit Channel, Integrations, Webhooks, Copy Webhook URL). Save with Ctrl+O, Enter, Ctrl+X. Never paste it into a chat.

## D3. Build and check the connections (sends one Discord test message)

```bash
cd ~/projects/api-switch-board/deploy && sudo docker compose build && sudo docker compose run --rm switchboard python -m switchboard check --discord
```

Expect:

```
AI-TOS API: connected, key accepted (AI-TOS says: ok)
AI-TOS Discord: test message sent
```

and the test message in your Discord channel. Stop here if either line says NOT or FAILED.

## D4. Switch the five workflows OFF in n8n, then start Switch Board

Do this in one sitting, so nothing runs twice or not at all.

1. In n8n, switch **off**: AI-TOS · Price feed, AI-TOS · Health check, AI-TOS · Approval alerts, AI-TOS · Daily check-in. Leave the Error catcher as it is.
2. Then start the runner:

```bash
cd ~/projects/api-switch-board/deploy && sudo docker compose up -d && sleep 5 && sudo docker logs ai-tos-switchboard 2>&1 | tail -3
```

The last line must say `Switch Board running: approval_alerts, daily_check_in, health_check, price_feed`.

## D5. Checks (read-only), after about 6 minutes

```bash
sudo docker exec ai-tos-switchboard python -c "import json,urllib.request; d=json.load(urllib.request.urlopen('http://127.0.0.1:8200/v1/status')); [print(f\"{j['title']:<20} {'ON ' if j['on'] else 'off'} {j['last_status'] or '-':<7} runs today {j['runs_today']:<4} failures {j['failures_today']}\") for j in d['jobs']]"
sudo docker ps --format '{{.Names}} {{.Ports}}' | grep switchboard
```

Expect Price feed, Health check and Approval alerts `ON ok` with runs today and 0 failures; Daily check-in `ON` with no run until 20:00. The `docker ps` line must show no published port. In the AI-TOS app, Home should show prices "as of" the last minute.

Tonight at 20:00 the daily check-in should arrive in Discord from Switch Board.

## P. The Switch Board app (switch jobs on and off from your phone or laptop)

The app has its own private address, `https://srv1874790.tailc01d25.ts.net:8444/`, so it installs and opens as its own app. AI-TOS's Caddy serves it (a second site, `:81`, on `127.0.0.1:8081`) and Tailscale Serve makes it reachable on your tailnet only. Needs AI-TOS PRs 58 and "Switch Board on its own address" merged.

**P1. Make the app key (no key on screen).** One random key, written to the two files that need it: Caddy's and Switch Board's. The phone never holds it.

```bash
cd ~/projects/AI-TOS/infrastructure/n8n && \
  (test -f switchboard-app.env || (umask 077 && printf 'SWITCHBOARD_APP_KEY=%s\n' "$(openssl rand -hex 32)" > switchboard-app.env)) && \
  chmod 600 switchboard-app.env && cd ~/projects/api-switch-board/deploy && \
  (umask 077 && sed -i '/^SWITCHBOARD_APP_KEY=/d' switchboard.env && grep '^SWITCHBOARD_APP_KEY=' ~/projects/AI-TOS/infrastructure/n8n/switchboard-app.env >> switchboard.env) && \
  grep -c '^SWITCHBOARD_APP_KEY=.\{64\}$' switchboard.env ~/projects/AI-TOS/infrastructure/n8n/switchboard-app.env
```

Both counts must be `1`.

**P2. Restart Switch Board and Caddy** (the AI-TOS app blinks for a second; nothing else restarts):

```bash
cd ~/projects/api-switch-board/deploy && docker compose build && docker compose up -d && \
cd ~/projects/AI-TOS/infrastructure/n8n && docker compose up -d --force-recreate caddy && sleep 3 && \
curl -s http://127.0.0.1:8081/api/status | python3 -c "import json,sys; d=json.load(sys.stdin); print('app can switch:', d['can_switch'], '| jobs on:', [j['name'] for j in d['jobs'] if j['on']])"
```

Expect `app can switch: True` and the live jobs. (Use `sudo docker` if your user isn't in the docker group.)

**P3. Give it its own tailnet address (once, needs your sudo password):**

```bash
sudo tailscale serve --bg --https=8444 http://127.0.0.1:8081 && tailscale serve status
```

The status must list `:8444` next to the existing `:443` and `:8443`. Nothing is opened to the internet: Tailscale Serve is tailnet-only.

**P4. Install it** (Tailscale on): open `https://srv1874790.tailc01d25.ts.net:8444/` in **Google Chrome** (phone) or Chrome/Edge (laptop). In a browser tab it only shows **Download**. Press it, open Switch Board from your home screen or Start menu, and choose a PIN (you can use the same digits as AI-TOS; Forgot PIN emails a code through AI-TOS). If you installed the earlier `/switchboard/` version, uninstall that one: the old link now forwards here.

Every switch asks you to confirm, starts or stops the job straight away, and is logged three ways: the app's Activity tab, a Discord message, and an AI-TOS notification. A switch made in the app wins over `jobs.json` for that job. The app can't run the price guard drill, can't switch on unbuilt jobs, and can't trade, approve or change AI-TOS settings.

**Undo the app only:** `sudo tailscale serve --https=8444 off`, and delete the key line from both files and run P2 again.

## Undo

```bash
cd ~/projects/api-switch-board/deploy && sudo docker compose down
```

Then switch the four workflows back **on** in n8n. Nothing in AI-TOS changed, so that's all.

## Later changes

To switch a job on or off: a pull request that changes `jobs.json` (switch the n8n copy off first), then

```bash
cd ~/projects/api-switch-board && git pull --ff-only && cd deploy && sudo docker compose build && sudo docker compose up -d
```

## G. Price guard drill and the auditor (paper only)

Do these after AI-TOS PR 57 (CP23 price guard) is merged and deployed with its own runbook, `docs/runbooks/CP23_PRICE_GUARD.md`.

**G1. Give the auditor its OpenAI key (no key on screen).** Make a new OpenAI project for the Governance auditor, create its key, then:

```bash
cd ~/projects/api-switch-board/deploy && read -rs -p "Paste the auditor's OpenAI key, then Enter: " K && echo && \
  printf 'OPENAI_API_KEY=%s\n' "$K" | sudo tee -a switchboard.env >/dev/null && unset K && \
  sudo docker compose run --rm switchboard python -m switchboard check
```

It should print `OpenAI: set up`. Without a key the auditor still runs and sends AI-TOS's findings as they are.

**G2. Switch the auditor on** by a pull request that sets `"governance_auditor": true` in `jobs.json` (switch the n8n Governance auditor workflow off first), then the "Later changes" command below. `"triggers": {"auditor_on_price_guard": true}` makes it audit at once, and again 5 minutes later, every time AI-TOS refuses a price, so it can say DRILL, FALSE PRICE or REAL MOVE.

**G3. Run a drill.** It never runs on a schedule and works only on paper (P) strategies. The real jobs keep running while it does.

```bash
cd ~/projects/api-switch-board/deploy
sudo docker compose run --rm switchboard python -m switchboard once price_guard_drill --strategies "Trend v1"        # one
sudo docker compose run --rm switchboard python -m switchboard once price_guard_drill --strategies "Trend v1,Other v2" # several
sudo docker compose run --rm switchboard python -m switchboard once price_guard_drill --strategies all                # all
```

Add `--asset ETH` or `--multiplier 3` to change the coin or how wrong the price is (default BTC at 0.3 times the real price). In Discord you should see **Drill passed** and the strategies it paused, then the auditor's report saying DRILL. If the guard misses it, the error catcher sends **Drill missed** instead.

**G4. Resume the paused strategies** in AI-TOS with CP23 runbook step G3. They stay paused until you do.

## W. Workflows (Milestone 1): move a job to the workflow engine, one at a time

After deploying this version, the three built-in workflows (Health check, Approval alerts, Daily check-in) are stored, but **every job still runs as its classic job**. Nothing changes until you move a job. A job runs as its classic job or as its workflow, never both, and a scheduled time slot never runs twice.

**W1. Look, and try one without touching anything outside** (dry run: no AI-TOS call, no Discord):

```bash
docker exec ai-tos-switchboard python -m switchboard workflow list
docker exec ai-tos-switchboard python -m switchboard workflow run health-check --dry
```

Expect every node `COMPLETED` and `COMPLETED: dry run: nothing new`.

**W2. Move Health check** (Discord is told; takes effect from its next 5-minute run):

```bash
docker exec ai-tos-switchboard python -m switchboard workflow use health_check workflow
```

**W3. Check after 15 minutes** (three runs, all COMPLETED):

```bash
docker exec ai-tos-switchboard python -m switchboard workflow executions health-check
```

Then, a day apart each: `approval_alerts`, then `daily_check_in` (its first workflow run is the next 20:00 Perth).

**Undo for one job** (back to its classic job from its next run):

```bash
docker exec ai-tos-switchboard python -m switchboard workflow use health_check classic
```

If Switch Board restarts in the middle of a workflow run, that run is marked FAILED and the error catcher tells Discord; it is not re-run automatically.
