# Switch Board runner: first deploy and moving the 5 live jobs off n8n

Switch Board runs the AI-TOS jobs in place of n8n. Step 1 moves the five live ones:

| Job | When (Perth) | Calls AI-TOS | Discord |
|---|---|---|---|
| Price feed | every minute | `POST /v1/market/prices/fetch` | never (a failure is quiet; Health check raises one stale-price alert) |
| Health check | every 5 minutes | `POST /v1/checks/health` | each new problem |
| Approval alerts | every 5 minutes | `POST /v1/checks/approvals` | each new approval |
| Daily check-in | every day 20:00 | `POST /v1/reports/daily` | the check-in |
| Error catcher | when any job fails | `POST /v1/notifications` | Discord first, then the app |

Paper trading (P), PIN reset email and Agent traffic are built and **off**. The Governance auditor and Assistant inbox agents are not built in Switch Board yet and can't be switched on. Only `jobs.json` switches jobs, and it only changes by a pull request you merge.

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
