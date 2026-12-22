import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from switchboard.config import ConfigError, load_switches
from switchboard.jobs import BY_NAME, Schedule
from switchboard.scheduler import Runner, next_run
from switchboard.status import snapshot
from tests.conftest import TOKEN

PERTH = ZoneInfo("Australia/Perth")
LIVE = {"price_feed", "health_check", "approval_alerts", "daily_check_in", "error_catcher"}


def sent(discord, path="/main"):
    return [b["content"] for m, p, b, _ in discord.calls if p == path]


def runner(ctx, store, on=LIVE):
    return Runner(ctx, store, {n: n in on for n in BY_NAME})


# --- jobs.json ------------------------------------------------------------------

def test_repo_jobs_json_has_exactly_the_five_live_jobs_on():
    from switchboard.config import ROOT
    switches = load_switches(ROOT / "jobs.json", set(BY_NAME))
    assert {n for n, on in switches.items() if on} == LIVE


def test_jobs_json_refuses_typos(tmp_path):
    f = tmp_path / "jobs.json"
    f.write_text(json.dumps({"jobs": {"price_fed": True}}))
    with pytest.raises(ConfigError, match="price_fed"):
        load_switches(f, set(BY_NAME))


def test_unbuilt_agents_cannot_be_switched_on():
    assert not BY_NAME["assistant_inbox"].built and BY_NAME["assistant_inbox"].run is None
    assert BY_NAME["governance_auditor"].built   # built for the price guard (still off on its nightly schedule)


# --- each job calls AI-TOS the way its n8n workflow did ---------------------------

def test_price_feed_calls_the_api_with_the_key(ctx, store, api):
    assert runner(ctx, store).run_job(BY_NAME["price_feed"])
    method, path, body, auth = api.calls[0]
    assert (method, path, body, auth) == ("POST", "/v1/market/prices/fetch", {}, f"Bearer {TOKEN}")


def test_price_feed_failure_is_quiet(ctx, store, api, discord):
    api.replies[("POST", "/v1/market/prices/fetch")] = (502, {"error": "CoinSpot down"})
    assert not runner(ctx, store).run_job(BY_NAME["price_feed"])
    assert sent(discord) == []                                   # no Discord message every minute
    assert "POST /v1/notifications" not in api.paths()
    assert store.recent_failures()[0]["job"] == "price_feed"


@pytest.mark.parametrize("job,path", [("health_check", "/v1/checks/health"),
                                      ("approval_alerts", "/v1/checks/approvals"),
                                      ("daily_check_in", "/v1/reports/daily")])
def test_new_alerts_go_to_discord(ctx, store, api, discord, job, path):
    api.replies[("POST", path)] = (200, {"new_alerts": [{"text": "one"}, {"text": "two"}]})
    assert runner(ctx, store).run_job(BY_NAME[job])
    assert sent(discord) == ["one", "two"]


def test_nothing_new_sends_nothing(ctx, store, api, discord):
    api.replies[("POST", "/v1/checks/health")] = (200, {"new_alerts": []})
    assert runner(ctx, store).run_job(BY_NAME["health_check"])
    assert sent(discord) == []


def test_discord_messages_cannot_ping_everyone(ctx, store, api, discord):
    api.replies[("POST", "/v1/checks/health")] = (200, {"new_alerts": [{"text": "@everyone hi"}]})
    runner(ctx, store).run_job(BY_NAME["health_check"])
    body = [b for m, p, b, _ in discord.calls][0]
    assert body["allowed_mentions"] == {"parse": []}


# --- error catcher -----------------------------------------------------------------

def test_failure_retries_once_then_tells_discord_first_then_the_app(ctx, store, api, discord):
    api.replies[("POST", "/v1/checks/health")] = (500, {"error": "database down"})
    assert not runner(ctx, store).run_job(BY_NAME["health_check"])
    assert api.paths().count("POST /v1/checks/health") == 2          # 2 tries, like n8n
    msg = sent(discord)
    assert len(msg) == 1 and msg[0].startswith("**[CRITICAL] Switch Board job failed: Health check**")
    assert "database down" in msg[0]
    note = [b for m, p, b, _ in api.calls if p == "/v1/notifications"][0]
    assert note["source"] == "switchboard" and note["severity"] == "CRITICAL" and note["category"] == "ALERT"
    assert note["dedupe_key"].startswith("switchboard-error:")
    assert store.recent_failures()[0]["alerted"] is True


def test_error_alert_still_reaches_discord_when_ai_tos_is_down(ctx, store, discord):
    ctx.api.base_url = "http://127.0.0.1:9"          # nothing listens here
    assert not runner(ctx, store).run_job(BY_NAME["approval_alerts"])
    assert len(sent(discord)) == 1 and "can't reach AI-TOS" in sent(discord)[0]


def test_a_crash_inside_a_job_is_caught(ctx, store, api, discord, monkeypatch):
    from switchboard import jobs
    api.replies[("POST", "/v1/checks/health")] = (200, {"new_alerts": "not a list"})
    assert runner(ctx, store).run_job(BY_NAME["health_check"])  # bad data is ignored, not a crash
    job = BY_NAME["health_check"]
    broken = jobs.Job(job.name, job.title, job.schedule, lambda c: 1 / 0, job.about)
    assert not runner(ctx, store).run_job(broken)
    assert "ZeroDivisionError" in sent(discord)[-1]


# --- switched-off jobs, built the same as in n8n ------------------------------------

def test_paper_trading_only_posts_whole_strategy_milestones(ctx, store, api, discord):
    api.replies[("POST", "/v1/paper/watch")] = (200, {"milestones": [
        {"strategy": "Trend v1", "strategy_complete": False},
        {"strategy": "Trend v1", "strategy_complete": True, "strategy_target": 20, "strategy_wins": 12,
         "strategy_closed": 20, "strategy_net_aud": 4.5}]})
    assert runner(ctx, store).run_job(BY_NAME["paper_trading"])
    assert api.paths()[:2] == ["POST /v1/paper/watch", "POST /v1/paper/run"]
    assert sent(discord) == ["Paper trading (P): Trend v1 has reached its goal of 20 trades. 12 of 20 won, "
                             "net +A$4.50 after costs. It is ready for your validation review in the app."]


def test_paper_trading_watcher_failure_is_visible_and_skips_the_runner(ctx, store, api, discord):
    api.replies[("POST", "/v1/paper/watch")] = (500, {"error": "InternalError: database down"})
    assert not runner(ctx, store).run_job(BY_NAME["paper_trading"])
    assert api.paths().count("POST /v1/paper/watch") == 2          # one retry for a passing problem
    assert "POST /v1/paper/run" not in api.paths()                   # no new entries while exits can't be checked
    state = store.states()["paper_trading"]
    assert state["last_status"] == "failed" and "HTTP 500" in state["last_summary"]
    assert "database down" in state["last_summary"] and state["last_failure_at"]
    (f,) = store.recent_failures()
    assert f["step"] == "POST /v1/paper/watch" and f["alerted"] is True
    assert "HTTP 500" in sent(discord)[0] and "runner was not called" in sent(discord)[0]


def test_paper_trading_watcher_retry_recovers(ctx, store, api, discord, monkeypatch):
    from switchboard import clients
    real = clients.AitosApi.call
    seen = {"n": 0}

    def flaky(self, method, path, *a, **kw):
        if path == "/v1/paper/watch":
            seen["n"] += 1
            if seen["n"] == 1:
                kw = {**kw, "tries": 1}
                api.replies[("POST", "/v1/paper/watch")] = (503, {"error": "busy"})
                try:
                    return real(self, method, path, *a, **kw)
                except clients.CallFailed:
                    api.replies[("POST", "/v1/paper/watch")] = (200, {"status": "OK", "summary": {"open_found": 1, "closed": 0}})
                    return real(self, method, path, *a, **kw)
        return real(self, method, path, *a, **kw)

    monkeypatch.setattr(clients.AitosApi, "call", flaky)
    assert runner(ctx, store).run_job(BY_NAME["paper_trading"])
    assert store.states()["paper_trading"]["last_summary"] == "watched 1 open, closed 0"


def test_paper_trading_names_itself_to_the_watcher(ctx, store, api, discord):
    api.replies[("POST", "/v1/paper/watch")] = (200, {"status": "OK"})
    assert runner(ctx, store).run_job(BY_NAME["paper_trading"])
    i = api.paths().index("POST /v1/paper/watch")
    sent_headers = {k.lower(): v for k, v in api.headers[i].items()}
    assert sent_headers.get("x-aitos-caller") == "switchboard:paper_trading"


def test_paper_trading_partial_watch_still_runs_the_runner_but_fails_visibly(ctx, store, api, discord):
    api.replies[("POST", "/v1/paper/watch")] = (200, {"status": "PARTIAL", "summary": {"failed": 1},
        "failed": [{"trade": "8da57c6e-0000", "asset": "ETH", "error_type": "ValueError", "error": "bad row"}]})
    assert not runner(ctx, store).run_job(BY_NAME["paper_trading"])
    assert "POST /v1/paper/run" in api.paths()
    s = store.states()["paper_trading"]["last_summary"]
    assert "1 trade check(s) failed" in s and "ETH 8da57c6e: ValueError: bad row" in s


def test_a_lasting_watcher_failure_alerts_once_per_30_minutes(ctx, store, api, discord):
    api.replies[("POST", "/v1/paper/watch")] = (500, {"error": "down"})
    r = runner(ctx, store)
    for _ in range(3):
        assert not r.run_job(BY_NAME["paper_trading"])
    assert len([m for m in sent(discord) if "Paper trading" in m]) == 1     # every failure kept, one alert
    assert [f["alerted"] for f in store.recent_failures()] == [False, False, True]
    api.replies[("POST", "/v1/paper/watch")] = (200, {"status": "OK"})
    assert r.run_job(BY_NAME["paper_trading"])                              # recovered
    import time; time.sleep(1.1)   # store times are to the second
    api.replies[("POST", "/v1/paper/watch")] = (500, {"error": "down again"})
    assert not r.run_job(BY_NAME["paper_trading"])
    assert len([m for m in sent(discord) if "Paper trading" in m]) == 2     # a new failure after a success alerts


def test_paper_trading_runs_never_overlap(ctx, store, api, discord):
    r = runner(ctx, store)
    r._running.add("paper_trading")          # the previous minute's run is still going
    assert not r.run_job(BY_NAME["paper_trading"])
    assert api.paths() == []


def test_pin_reset_emails_the_code_and_never_sends_it_to_discord(ctx, store, api, discord):
    api.replies[("POST", "/v1/pin-reset/outbox")] = (200, {"mail": {"to": "me@example.com", "from": "me@example.com",
                                                                  "code": "123456", "minutes": 10}})
    ctx.mailer.fail_times = 1                        # first try fails, retried once
    assert runner(ctx, store).run_job(BY_NAME["pin_reset_email"])
    assert ctx.mailer.sent[0][2] == "Your AI-TOS PIN reset code: 123456"
    assert all("123456" not in m for m in sent(discord)) and len(sent(discord)) == 1


def test_agent_traffic_marks_copied_only_after_discord_accepts(ctx, store, api, discord):
    api.replies[("GET", "/v1/agents/messages/pending-copies")] = (200, {"pending": [
        {"message_id": "a", "text": "hello"}, {"message_id": "b", "text": "fails"}]})
    discord.replies[("POST", "/agents")] = (204, {})
    real_send = ctx.agents_discord.send

    def send(text, **kw):
        if text == "fails":
            from switchboard.clients import CallFailed
            raise CallFailed("AI-TOS Agents Discord: HTTP 500")
        real_send(text, **kw)
    ctx.agents_discord.send = send
    assert runner(ctx, store).run_job(BY_NAME["agent_traffic"])
    assert "POST /v1/agents/messages/a/copied" in api.paths()
    assert "POST /v1/agents/messages/b/copied" not in api.paths()


# --- schedule (Perth time) -------------------------------------------------------------

@pytest.mark.parametrize("after,schedule,expected", [
    ("2026-12-11 14:03:20", Schedule(every_minutes=1), "2026-12-11 14:04:00"),
    ("2026-12-11 14:03:20", Schedule(every_minutes=5), "2026-12-11 14:05:00"),
    ("2026-12-11 14:05:00", Schedule(every_minutes=5), "2026-12-11 14:10:00"),
    ("2026-12-11 19:59:59", Schedule(daily_at=(20, 0)), "2026-12-11 20:00:00"),
    ("2026-12-11 20:00:00", Schedule(daily_at=(20, 0)), "2026-12-12 20:00:00"),
    ("2026-12-31 23:58:00", Schedule(every_minutes=15), "2027-01-01 00:00:00"),
])
def test_next_run(after, schedule, expected):
    t = datetime.fromisoformat(after).replace(tzinfo=PERTH)
    assert next_run(schedule, t) == datetime.fromisoformat(expected).replace(tzinfo=PERTH)


def test_only_switched_on_jobs_are_scheduled(ctx, store):
    assert {j.name for j in runner(ctx, store).schedulable()} == LIVE - {"error_catcher"}


def test_status_shows_every_job_and_its_switch(ctx, store, api):
    r = runner(ctx, store)
    r.run_job(BY_NAME["price_feed"])
    s = snapshot(r)
    by = {j["name"]: j for j in s["jobs"]}
    assert set(by) == set(BY_NAME)
    assert by["price_feed"]["on"] and by["price_feed"]["last_status"] == "ok" and by["price_feed"]["next_run"]
    assert not by["paper_trading"]["on"] and by["paper_trading"]["next_run"] is None
    assert s["discord"] == {"main": True, "agents": True}
    assert TOKEN not in json.dumps(s)
