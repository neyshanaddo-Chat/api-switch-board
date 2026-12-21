"""Switching jobs from the phone app: who may, what may be switched, and that it is logged."""

import json
import threading
import urllib.error
import urllib.request

import pytest

from switchboard.jobs import BY_NAME
from switchboard.scheduler import Runner, SwitchRefused
from switchboard.status import make_server, snapshot
from switchboard.store import Store
from tests.test_jobs import LIVE, sent

KEY = "k" * 40


def runner(ctx, store, on=LIVE):
    return Runner(ctx, store, {n: n in on for n in BY_NAME})


@pytest.fixture
def server(ctx, store, monkeypatch, tmp_path):
    monkeypatch.setenv("SWITCHBOARD_APP_KEY", KEY)
    app = tmp_path / "app"
    (app / "icons").mkdir(parents=True)
    (app / "index.html").write_text("<!DOCTYPE html><title>Switch Board</title>")
    (app / "manifest.webmanifest").write_text("{}")
    (tmp_path / "secret.txt").write_text("nope")
    r = runner(ctx, store)
    srv = make_server(r, "127.0.0.1", 0, app_dir=app)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield r, f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def call(url, method="GET", body=None, key=KEY, ctype="application/json"):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if key:
        req.add_header("X-Switch-Key", key)
    if data is not None:
        req.add_header("Content-Type", ctype)
    try:
        with urllib.request.urlopen(req, timeout=5) as res:
            return res.status, res.read(), res.headers
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), exc.headers


def test_owner_switches_a_job_on_and_it_is_saved_logged_and_announced(ctx, store, api, discord):
    r = runner(ctx, store)
    r.set_switch("paper_trading", True)
    assert r.switches["paper_trading"] and "paper_trading" in {j.name for j in r.schedulable()}
    assert store.switch_overrides()["paper_trading"] is True
    assert store.switch_log()[0] == {"at": store.switch_log()[0]["at"], "job": "paper_trading", "on": True, "source": "app"}
    assert any("Paper trading (P) switched ON" in t for t in sent(discord))
    note = [b for m, p, b, _ in api.calls if p == "/v1/notifications"][0]
    assert note["category"] == "SYSTEM" and note["title"] == "Paper trading (P) switched ON"


def test_app_switches_survive_a_restart(ctx, store, tmp_path):
    db = tmp_path / "sb.db"
    s1 = Store(db)
    runner(ctx, s1).set_switch("health_check", False)
    assert Store(db).switch_overrides() == {"health_check": False}


@pytest.mark.parametrize("job, why", [
    ("assistant_inbox", "isn't built"),
    ("price_guard_drill", "run by hand"),
    ("nope", "no job"),
])
def test_unbuilt_manual_and_unknown_jobs_cannot_be_switched(ctx, store, job, why):
    with pytest.raises(SwitchRefused, match=why):
        runner(ctx, store).set_switch(job, True)
    assert store.switch_log() == []


def test_jobs_missing_their_setup_cannot_be_switched_on(ctx, store):
    ctx.agents_discord._webhook = None
    with pytest.raises(SwitchRefused, match="DISCORD_AGENTS_WEBHOOK_URL"):
        runner(ctx, store).set_switch("agent_traffic", True)
    runner(ctx, store).set_switch("agent_traffic", False)    # switching off is always allowed


def test_the_loop_picks_up_a_switch_without_a_restart(ctx, store):
    r = runner(ctx, store, on={"price_feed"})
    started = []
    r.run_job = lambda job, reason=None, slot=None: started.append(job.name)
    clock = [r._clock()]
    r._clock = lambda: clock[0]
    t = threading.Thread(target=r.loop, daemon=True)
    t.start()
    r.set_switch("price_feed", False)
    r.set_switch("health_check", True)
    clock[0] += 400                      # five-plus minutes later
    r._wake.set()
    import time
    for _ in range(50):
        if "health_check" in started:
            break
        time.sleep(0.05)
    r.stop()
    t.join(2)
    assert "health_check" in started and "price_feed" not in started


def test_status_says_what_can_be_switched(ctx, store, monkeypatch):
    monkeypatch.delenv("SWITCHBOARD_APP_KEY", raising=False)
    s = snapshot(runner(ctx, store))
    by = {j["name"]: j for j in s["jobs"]}
    assert not s["can_switch"]
    assert by["paper_trading"]["switchable"] and not by["assistant_inbox"]["switchable"]
    assert by["price_guard_drill"]["why_not"].endswith("(see the runbook).")


# --- over HTTP (what Caddy passes on) ---------------------------------------------

def test_http_switch_needs_the_app_key(server, api, discord):
    r, base = server
    assert call(base + "/switchboard/api/switches", "POST", {"job": "paper_trading", "on": True}, key=None)[0] == 403
    assert call(base + "/switchboard/api/switches", "POST", {"job": "paper_trading", "on": True}, key="x" * 40)[0] == 403
    assert not r.switches["paper_trading"]
    status, body, _ = call(base + "/switchboard/api/switches", "POST", {"job": "paper_trading", "on": True})
    assert status == 200 and json.loads(body)["on"] is True and r.switches["paper_trading"]


def test_http_switch_refuses_bad_requests(server):
    _, base = server
    assert call(base + "/switchboard/api/switches", "POST", {"job": "paper_trading", "on": "yes"})[0] == 400
    assert call(base + "/switchboard/api/switches", "POST", {"job": "paper_trading", "on": True}, ctype="text/plain")[0] == 415
    assert call(base + "/switchboard/api/switches", "POST", {"job": "assistant_inbox", "on": True})[0] == 409
    assert call(base + "/v1/status", "POST", {})[0] == 405


def test_without_an_app_key_on_the_server_nothing_can_be_switched(server, monkeypatch):
    _, base = server
    monkeypatch.setenv("SWITCHBOARD_APP_KEY", "short")
    status, body, _ = call(base + "/switchboard/api/switches", "POST", {"job": "paper_trading", "on": True})
    assert status == 403 and b"isn't set up" in body


def test_serves_the_app_and_nothing_outside_it(server):
    _, base = server
    status, body, headers = call(base + "/switchboard/")
    assert status == 200 and b"Switch Board" in body and headers["Cache-Control"] == "no-cache"
    assert call(base + "/switchboard/manifest.webmanifest")[2]["Content-Type"] == "application/manifest+json"
    assert call(base + "/switchboard/../secret.txt")[0] == 404
    assert call(base + "/switchboard/%2e%2e/secret.txt")[0] == 404
    assert call(base + "/switchboard/api/status")[0] == 200
    s = json.loads(call(base + "/switchboard/api/status")[1])
    assert KEY not in json.dumps(s)


def test_status_lists_projects_and_tags_every_job_with_one(ctx, store):
    snap = snapshot(runner(ctx, store))
    ids = [p["id"] for p in snap["projects"]]
    assert ids == ["ai-tos"]
    assert all(j["project"] in ids for j in snap["jobs"])
    ai = snap["projects"][0]
    assert ai["name"] == "AI-TOS"
    assert ai["jobs"] == len(snap["jobs"])
    assert ai["on"] == sum(1 for j in snap["jobs"] if j["on"])
