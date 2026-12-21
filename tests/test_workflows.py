"""Milestone 1 workflow engine: definitions, validator, engine, idempotency, runner switch, read APIs."""

import copy
import json
import threading
import urllib.error
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from switchboard.jobs import BY_NAME, Schedule
from switchboard.scheduler import Runner
from switchboard.status import make_server, snapshot
from switchboard.workflows.engine import Engine
from switchboard.workflows.model import validate
from switchboard.workflows.runner import BUILTIN, RunnerRefused, Workflows
from switchboard.workflows.store import VersionConflict, WorkflowStore, scrub
from tests.test_jobs import LIVE, sent

PERTH = ZoneInfo("Australia/Perth")
SLOT = datetime(2026, 12, 21, 14, 5, tzinfo=PERTH)


def builtin(name):
    return json.loads((BUILTIN / f"{name}.json").read_text())


@pytest.fixture
def wstore():
    return WorkflowStore(":memory:")


@pytest.fixture
def sleeps():
    return []


@pytest.fixture
def wf(ctx, wstore, sleeps):
    w = Workflows(ctx, wstore, Engine(ctx, wstore, sleep=sleeps.append))
    w.seed()
    return w


def aitos_calls(api, path):
    return [c for c in api.calls if c[1] == path]


# --- definitions and the validator ------------------------------------------------

@pytest.mark.parametrize("name,job", [("health-check", "health_check"), ("approval-alerts", "approval_alerts"),
                                      ("daily-check-in", "daily_check_in")])
def test_builtin_workflows_are_valid_and_keep_their_jobs_schedule(name, job):
    d = builtin(name)
    assert validate(d, for_activation=True) == []
    assert d["replaces_job"] == job
    cfg = d["nodes"][0]["config"]
    sched = BY_NAME[job].schedule
    if sched.daily_at:
        assert cfg["daily_at"] == f"{sched.daily_at[0]:02d}:{sched.daily_at[1]:02d}"
    else:
        assert cfg["every_minutes"] == sched.every_minutes


def broken(**change):
    d = builtin("health-check")
    for k, v in change.items():
        d[k] = v
    return d


def test_validator_names_each_problem():
    d = builtin("health-check")
    d["nodes"].append(copy.deepcopy(d["nodes"][1]))
    assert any("used twice" in e for e in validate(d))

    d = builtin("health-check")
    d["nodes"][1]["type"] = "trade.execute"
    assert any("unknown type" in e for e in validate(d))

    d = builtin("health-check")
    d["nodes"].append({"id": "lonely", "type": "flow.end", "name": "Lonely"})
    assert any("not reachable" in e for e in validate(d))

    d = builtin("health-check")
    d["connections"].append({"from": "discord", "to": "aitos"})
    assert any("loops back" in e for e in validate(d))

    d = builtin("health-check")
    d["nodes"].append({"id": "t2", "type": "trigger.manual", "name": "Also"})
    d["connections"].append({"from": "t2", "to": "aitos"})
    assert any("exactly one trigger" in e for e in validate(d))

    d = builtin("health-check")
    d["layout"]["orientation"] = 45
    assert any("orientation" in e for e in validate(d))

    assert any("must be a JSON object" in e for e in validate([]))


def test_unbuilt_and_unlisted_actions_can_be_drafted_but_not_switched_on():
    d = builtin("health-check")
    d["nodes"][3] = {"id": "discord", "type": "flow.approval", "name": "Wait for Neyshan"}
    assert validate(d) == []
    assert any("isn't built yet" in e for e in validate(d, for_activation=True))

    d = builtin("health-check")
    d["nodes"][1]["config"]["action"] = "paper.approve"
    assert any("allowed AI-TOS action" in e for e in validate(d))


def test_rotation_is_presentation_only(ctx, api, discord, wstore):
    """The same workflow at 0 and 270 degrees runs the same nodes in the same order."""
    api.replies[("POST", "/v1/checks/health")] = (200, {"new_alerts": [{"text": "a"}]})
    orders = []
    for deg in (0, 270):
        d = builtin("health-check")
        d["layout"]["orientation"] = deg
        d["id"] = f"hc-{deg}"
        ex = Engine(ctx, wstore).run(d, "manual")
        orders.append([n["node_id"] for n in ex["nodes"]])
    assert orders[0] == orders[1] == ["start", "aitos", "any_new", "discord", "done"]


# --- the engine --------------------------------------------------------------------

def test_engine_runs_the_true_branch_and_records_every_node(wf, api, discord):
    api.replies[("POST", "/v1/checks/health")] = (200, {"new_alerts": [{"text": "Price feed stale"}, {"text": "DB slow"}]})
    ex = wf.engine.run(wf.store.get("health-check"), "manual")
    assert ex["status"] == "COMPLETED"
    assert ex["result"]["summary"] == "2 sent to Discord"
    assert sent(discord) == ["Price feed stale", "DB slow"]
    assert [n["node_id"] for n in ex["nodes"]] == ["start", "aitos", "any_new", "discord", "done"]
    assert all(n["status"] == "COMPLETED" and n["duration_ms"] is not None for n in ex["nodes"])
    assert ex["nodes"][2]["outputs"] == {"result": True}
    assert ex["duration_ms"] is not None and ex["finished_at"]


def test_engine_takes_the_false_branch_when_nothing_is_new(wf, api, discord):
    api.replies[("POST", "/v1/checks/health")] = (200, {"new_alerts": []})
    ex = wf.engine.run(wf.store.get("health-check"), "manual")
    assert ex["status"] == "COMPLETED" and ex["result"]["summary"] == "nothing new"
    assert [n["node_id"] for n in ex["nodes"]] == ["start", "aitos", "any_new", "done"]
    assert sent(discord) == []


def test_engine_retries_with_backoff_then_names_the_failed_node(wf, api, discord, sleeps):
    api.replies[("POST", "/v1/checks/health")] = (500, {"error": "database down"})
    ex = wf.engine.run(wf.store.get("health-check"), "manual")
    assert ex["status"] == "FAILED"
    assert ex["error_node"] == "aitos"
    assert "AI-TOS checks itself" in ex["error"] and "after 2 tries" in ex["error"]
    assert [n["attempt"] for n in ex["nodes"] if n["node_id"] == "aitos"] == [1, 2]
    assert sleeps == [5.0]
    assert len(aitos_calls(api, "/v1/checks/health")) == 2


def test_backoff_doubles_each_try(ctx, wstore, api):
    sleeps = []
    d = builtin("health-check")
    d["nodes"][1]["config"]["retry"] = {"tries": 4, "backoff_s": 2}
    api.replies[("POST", "/v1/checks/health")] = (500, {})
    Engine(ctx, wstore, sleep=sleeps.append).run(d, "manual")
    assert sleeps == [2.0, 4.0, 8.0]


def test_the_same_slot_never_runs_twice(wf, api):
    api.replies[("POST", "/v1/checks/health")] = (200, {"new_alerts": []})
    first = wf.run_job("health_check", SLOT)
    again = wf.run_job("health_check", SLOT)
    assert first["status"] == "COMPLETED" and again["status"] == "DUPLICATE"
    assert len(aitos_calls(api, "/v1/checks/health")) == 1


def test_a_dry_run_calls_nothing_outside(wf, api, discord):
    ex = wf.engine.run(wf.store.get("health-check"), "manual", dry=True)
    assert ex["status"] == "COMPLETED" and ex["dry"] is True
    assert ex["result"]["summary"].startswith("dry run")
    assert api.calls == [] and sent(discord) == []
    assert [n for n in ex["nodes"] if n["node_id"] == "discord"][0]["outputs"] == {"sent": 0, "would_send": 1}


def test_an_invalid_definition_is_recorded_as_failed_not_run(ctx, wstore, api):
    d = builtin("health-check")
    d["nodes"][1]["config"]["action"] = "paper.approve"
    ex = Engine(ctx, wstore).run(d, "manual")
    assert ex["status"] == "FAILED" and "allowed AI-TOS action" in ex["error"]
    assert api.calls == []


# --- the store ----------------------------------------------------------------------

def test_versions_never_change(wstore):
    d = builtin("health-check")
    assert wstore.save_version(d, "test") is True
    assert wstore.save_version(d, "test") is False
    d["name"] = "Changed"
    with pytest.raises(VersionConflict):
        wstore.save_version(d, "test")
    d["version"] = 2
    assert wstore.save_version(d, "test") is True
    assert wstore.get("health-check")["name"] == "Changed"
    assert wstore.get("health-check", 1)["name"] == "Health check"
    assert [v["version"] for v in wstore.versions("health-check")] == [2, 1]


def test_restart_marks_unfinished_executions_failed(wstore):
    assert wstore.start_execution("e1", "health-check", 1, "manual", "k1", None, False)
    wstore.set_current("e1", "aitos")
    stuck = wstore.recover_interrupted()
    assert [e["id"] for e in stuck] == ["e1"]
    ex = wstore.execution("e1")
    assert ex["status"] == "FAILED" and ex["error_node"] == "aitos" and "restart" in ex["error"]


def test_secrets_never_reach_the_log():
    text = scrub({"x": "https://discord.com/api/webhooks/123/abc", "h": "Bearer abc.def", "k": "sk-abcdefghijkl"})
    assert "discord.com/api/webhooks" not in text and "abc.def" not in text and "sk-abc" not in text


# --- classic or workflow, never both -------------------------------------------------

def test_a_job_runs_classic_until_moved_then_only_as_its_workflow(ctx, store, wf, api, discord):
    api.replies[("POST", "/v1/checks/health")] = (200, {"new_alerts": [{"text": "hello"}]})
    r = Runner(ctx, store, {n: n in LIVE for n in BY_NAME})
    r.workflows = wf
    assert wf.mode("health_check") == "classic"
    assert r.run_job(BY_NAME["health_check"], slot=SLOT)
    assert wf.store.executions() == []          # classic: no workflow execution

    wf.use("health_check", "workflow", "test")
    assert r.run_job(BY_NAME["health_check"], slot=SLOT)
    assert r.run_job(BY_NAME["health_check"], slot=SLOT)    # same slot again: skipped
    execs = wf.store.executions("health-check")
    assert len(execs) == 1 and execs[0]["status"] == "COMPLETED"
    assert store.states()["health_check"]["last_summary"] == "1 sent to Discord"
    assert len(aitos_calls(api, "/v1/checks/health")) == 2   # once classic, once workflow


def test_a_failed_workflow_goes_to_the_error_catcher(ctx, store, wf, api, discord):
    api.replies[("POST", "/v1/checks/health")] = (500, {"error": "down"})
    r = Runner(ctx, store, {n: n in LIVE for n in BY_NAME})
    r.workflows = wf
    wf.use("health_check", "workflow", "test")
    assert r.run_job(BY_NAME["health_check"], slot=SLOT) is False
    alert = sent(discord)[-1]
    assert "Health check" in alert and "workflow node aitos" in alert and "execution" in alert
    assert store.recent_failures()[0]["step"] == "workflow node aitos"


def test_moving_a_job_is_refused_without_a_valid_workflow(wf):
    with pytest.raises(RunnerRefused, match="no workflow"):
        wf.use("paper_trading", "workflow", "test")
    with pytest.raises(RunnerRefused):
        wf.use("health_check", "sideways", "test")
    assert wf.mode("paper_trading") == "classic"


def test_status_shows_which_runner_each_job_uses(ctx, store, wf):
    r = Runner(ctx, store, {n: n in LIVE for n in BY_NAME})
    r.workflows = wf
    wf.use("approval_alerts", "workflow", "test")
    jobs = {j["name"]: j for j in snapshot(r)["jobs"]}
    assert jobs["approval_alerts"]["runner"] == "workflow" and jobs["approval_alerts"]["workflow_id"] == "approval-alerts"
    assert jobs["health_check"]["runner"] == "classic"
    assert jobs["paper_trading"]["workflow_id"] is None


# --- read APIs for the canvas ---------------------------------------------------------

@pytest.fixture
def server(ctx, store, wf, tmp_path):
    r = Runner(ctx, store, {n: n in LIVE for n in BY_NAME})
    r.workflows = wf
    app = tmp_path / "app"
    app.mkdir()
    (app / "index.html").write_text("<!DOCTYPE html>")
    srv = make_server(r, "127.0.0.1", 0, app_dir=app)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}/switchboard/api"
    srv.shutdown()


def get(url, method="GET"):
    req = urllib.request.Request(url, method=method, data=b"{}" if method == "POST" else None)
    try:
        with urllib.request.urlopen(req, timeout=5) as res:
            return res.status, json.loads(res.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def test_read_apis_serve_definitions_and_executions(server, wf, api):
    api.replies[("POST", "/v1/checks/health")] = (200, {"new_alerts": []})
    ex = wf.engine.run(wf.store.get("health-check"), "manual")

    code, body = get(server + "/workflows")
    assert code == 200 and {w["id"] for w in body["workflows"]} == {"health-check", "approval-alerts", "daily-check-in"}
    hc = next(w for w in body["workflows"] if w["id"] == "health-check")
    assert hc["replaces_job"] == "health_check" and hc["last_execution"]["id"] == ex["id"]

    code, body = get(server + "/workflows/health-check")
    assert code == 200 and body["definition"]["nodes"][0]["id"] == "start"
    assert body["node_status"]["aitos"]["status"] == "COMPLETED" and body["problems"] == []
    assert body["runs_job"] is None

    code, body = get(server + "/executions?workflow=health-check")
    assert code == 200 and body["executions"][0]["id"] == ex["id"]
    code, body = get(server + "/executions/" + ex["id"])
    assert code == 200 and len(body["nodes"]) == 4

    code, body = get(server + "/node-types")
    assert code == 200 and len(body["node_types"]) == 19
    assert get(server + "/workflows/nope")[0] == 404
    assert get(server + "/executions/nope")[0] == 404
    assert get(server + "/workflows", "POST")[0] == 405
