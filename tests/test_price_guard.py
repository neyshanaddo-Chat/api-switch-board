"""The price guard drill (P), guard alerts from the price feed, and the auditor they start."""

import json

import pytest

from switchboard.clients import OpenAI
from switchboard.config import ROOT, load_extras
from switchboard.jobs import BY_NAME
from switchboard.scheduler import Runner
from tests.conftest import _serve, Fake

AUDIT = {"day": "2026-12-11", "overall": "WARNING", "message_kind": "REPORT", "checks": [
    {"check": "price_guard", "title": "Price guard", "status": "WARNING", "detail": "1 paper (P) drill",
     "items": [{"finding": "DRILL: a fake price sent on purpose; the guard caught it"}]}]}
DRILL_OK = {"mode": "PAPER", "caught": True, "fake_price": "45000.00", "real_price": "150000",
            "paused": [{"strategy": "Trend v1", "asset": "BTC"}],
            "new_alerts": [{"text": "**[WARNING] Drill passed: price guard caught a fake BTC price**"}]}


class InlineTimer:
    started = []

    def __init__(self, delay, fn, args=(), kwargs=None):
        self.delay, self.fn, self.args, self.kwargs, self.daemon = delay, fn, args, kwargs or {}, True

    def start(self):
        InlineTimer.started.append(self.delay)
        if self.delay == 0:
            self.fn(*self.args, **self.kwargs)


@pytest.fixture
def openai():
    fake = _serve(Fake())
    fake.replies[("POST", "/v1/chat/completions")] = (200, {
        "choices": [{"message": {"content": "1 drill today: the guard caught a fake BTC price; Trend v1 (BTC) paused."}}],
        "usage": {"prompt_tokens": 900, "completion_tokens": 60}})
    yield fake
    fake.server.shutdown()


@pytest.fixture
def wired(ctx, api, openai):
    ctx.openai = OpenAI("sk-test", sleep=lambda s: None, url=openai.url + "/v1/chat/completions")
    ctx.drill = {"asset": "BTC", "multiplier": 0.3, "strategies": ["Trend v1"]}
    api.replies[("POST", "/v1/agents/governance_auditor/runs")] = (200, {"accepted": True, "run_id": "run-1", "model": "gpt-5-mini"})
    api.replies[("GET", "/v1/audit/daily")] = (200, AUDIT)
    api.replies[("POST", "/v1/drills/price-guard")] = (200, DRILL_OK)
    InlineTimer.started = []
    return ctx


def make_runner(ctx, store, auditor_trigger=True):
    return Runner(ctx, store, {n: n == "error_catcher" for n in BY_NAME}, triggers={"auditor_on_price_guard": auditor_trigger},
                  timer=InlineTimer)


def sent(discord):
    return [b["content"] for m, p, b, _ in discord.calls if p == "/main"]


def test_repo_jobs_json_drill_is_paper_on_all_and_the_auditor_trigger_is_on():
    drill, triggers = load_extras(ROOT / "jobs.json")
    assert drill == {"asset": "BTC", "multiplier": 0.3, "strategies": "all"}
    assert triggers == {"auditor_on_price_guard": True}


def test_the_drill_is_paper_only_and_names_its_targets(wired, store, api):
    assert make_runner(wired, store).run_job(BY_NAME["price_guard_drill"])
    body = [b for m, p, b, _ in api.calls if p == "/v1/drills/price-guard"][0]
    assert body == {"mode": "P", "asset": "BTC", "multiplier": 0.3, "strategies": ["Trend v1"]}


def test_a_drill_tells_discord_and_starts_the_auditor_who_reports_to_assistant_and_discord(wired, store, api, discord, openai):
    assert make_runner(wired, store).run_job(BY_NAME["price_guard_drill"])
    paths = api.paths()
    assert paths.index("POST /v1/drills/price-guard") < paths.index("POST /v1/agents/governance_auditor/runs")
    assert "GET /v1/audit/daily" in paths
    msg = [b for m, p, b, _ in api.calls if p == "/v1/agents/governance_auditor/messages"][0]
    assert msg["to"] == "assistant" and msg["subject"] == "Price guard audit 2026-12-11: items to check"
    assert msg["body"].startswith("1 drill today")
    finish = [b for m, p, b, _ in api.calls if p.endswith("/finish")][0]
    assert finish == {"status": "SUCCEEDED", "input_tokens": 900, "output_tokens": 60}
    # the model got AI-TOS's audit, findings included, and the price guard instructions
    req = [b for m, p, b, _ in openai.calls][0]
    assert "DRILL: a fake price" in req["messages"][1]["content"] and "Price guard" in req["messages"][0]["content"]
    assert sent(discord)[0].startswith("**[WARNING] Drill passed")
    assert sent(discord)[1].startswith("**Governance auditor: Price guard audit")


def test_a_missed_drill_fails_loudly(wired, store, api, discord):
    api.replies[("POST", "/v1/drills/price-guard")] = (200, dict(DRILL_OK, caught=False, paused=[], new_alerts=[]))
    assert not make_runner(wired, store).run_job(BY_NAME["price_guard_drill"])
    assert any("MISSED a fake BTC price" in m for m in sent(discord))


def test_a_refused_live_price_alerts_and_audits_now_and_again_later(wired, store, api, discord):
    api.replies[("POST", "/v1/market/prices/fetch")] = (200, {"price_guard": {"not_believed": ["BTC"]},
                                                            "new_alerts": [{"text": "**[CRITICAL] Price guard: BTC price not believed**"}]})
    assert make_runner(wired, store).run_job(BY_NAME["price_feed"])
    assert sent(discord)[0].startswith("**[CRITICAL] Price guard")
    assert InlineTimer.started == [0, 300]          # audit now, and a follow-up in 5 minutes
    run = [b for m, p, b, _ in api.calls if p == "/v1/agents/governance_auditor/runs"][0]
    assert run["task"] == "Price guard: BTC price not believed"


def test_a_normal_price_feed_starts_nothing(wired, store, api, discord):
    api.replies[("POST", "/v1/market/prices/fetch")] = (200, {"price_guard": {"not_believed": []}, "new_alerts": []})
    assert make_runner(wired, store).run_job(BY_NAME["price_feed"])
    assert InlineTimer.started == [] and sent(discord) == []


def test_no_auditor_when_the_trigger_is_off(wired, store, api):
    assert make_runner(wired, store, auditor_trigger=False).run_job(BY_NAME["price_guard_drill"])
    assert "POST /v1/agents/governance_auditor/runs" not in api.paths()


def test_repeated_trips_audit_at_most_once_every_4_minutes(wired, store, api):
    api.replies[("POST", "/v1/market/prices/fetch")] = (200, {"price_guard": {"not_believed": ["BTC"]}, "new_alerts": []})
    r = make_runner(wired, store)
    r.run_job(BY_NAME["price_feed"])
    r.run_job(BY_NAME["price_feed"])
    assert api.paths().count("POST /v1/agents/governance_auditor/runs") == 1


def test_when_the_model_fails_the_raw_findings_still_go_out(wired, store, api, discord, openai):
    openai.replies[("POST", "/v1/chat/completions")] = (500, {})
    make_runner(wired, store).run_job(BY_NAME["price_guard_drill"])
    msg = [b for m, p, b, _ in api.calls if p == "/v1/agents/governance_auditor/messages"][0]
    assert "the report writer failed" in msg["body"] and "DRILL: a fake price" in msg["body"]
    finish = [b for m, p, b, _ in api.calls if p.endswith("/finish")][0]
    assert finish["status"] == "FAILED"


def test_a_refused_auditor_run_is_not_a_failure(wired, store, api):
    api.replies[("POST", "/v1/agents/governance_auditor/runs")] = (200, {"accepted": False, "reason": "over its daily message cap"})
    r = make_runner(wired, store)
    assert r.run_job(BY_NAME["governance_auditor"], reason="test")
    assert "GET /v1/audit/daily" not in api.paths()
