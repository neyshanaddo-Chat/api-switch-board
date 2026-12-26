"""Edit Mode's one write: save an edited workflow as its next version, never activating anything."""
import copy
import json
import threading
import urllib.error
import urllib.request

import pytest

from switchboard.jobs import BY_NAME
from switchboard.scheduler import Runner
from switchboard.status import make_server
from switchboard.workflows.runner import SaveRefused
from tests.test_jobs import LIVE
from tests.test_workflows import sleeps, wf, wstore  # noqa: F401  (fixtures)

KEY = "k" * 40


@pytest.fixture
def url(ctx, store, wf, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("SWITCHBOARD_APP_KEY", KEY)
    r = Runner(ctx, store, {n: n in LIVE for n in BY_NAME})
    r.workflows = wf
    app = tmp_path / "app"
    app.mkdir()
    (app / "index.html").write_text("<!DOCTYPE html>")
    srv = make_server(r, "127.0.0.1", 0, app_dir=app)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}/switchboard/api/workflows/health-check/versions"
    srv.shutdown()


def post(url, body, key=KEY):
    headers = {"Content-Type": "application/json"}
    if key:
        headers["X-Switch-Key"] = key
    req = urllib.request.Request(url, method="POST", data=json.dumps(body).encode(), headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=5) as res:
            return res.status, json.loads(res.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def edited(wf, name="Health check (edited)"):  # noqa: F811
    d = copy.deepcopy(wf.store.get("health-check"))
    d["name"] = name
    d["layout"]["positions"]["discord"] = [1, 3]
    return d


def test_save_makes_the_next_version_and_switches_nothing(url, wf, ctx):  # noqa: F811
    code, body = post(url, {"base_version": 1, "definition": edited(wf)})
    assert code == 200 and body == {"id": "health-check", "version": 2, "runs_jobs": []}
    assert wf.store.get("health-check")["name"] == "Health check (edited)"
    assert wf.store.get("health-check", 1)["name"] == "Health check"   # old versions never change
    assert wf.mode("health_check") == "classic"                       # saving never activates
    assert wf.store.versions("health-check")[0]["saved_by"] == "app"


def test_save_needs_the_app_key(url, wf):  # noqa: F811
    assert post(url, {"base_version": 1, "definition": edited(wf)}, key=None)[0] == 403
    assert post(url, {"base_version": 1, "definition": edited(wf)}, key="x" * 40)[0] == 403
    assert wf.store.get("health-check")["version"] == 1


def test_stale_edit_is_a_conflict(url, wf):  # noqa: F811
    assert post(url, {"base_version": 1, "definition": edited(wf, "first")})[0] == 200
    code, body = post(url, {"base_version": 1, "definition": edited(wf, "second")})
    assert code == 409 and "Reload" in body["error"]
    assert wf.store.get("health-check")["name"] == "first"


@pytest.mark.parametrize("change, words", [
    (lambda d: d.update(project_id="other"), "project_id"),
    (lambda d: d.update(replaces_job="paper_trading"), "replaces_job"),
    (lambda d: d.update(id="approval-alerts"), "id"),
    (lambda d: d["nodes"][1]["config"].update(api_key="sk-123"), "Credentials"),
    (lambda d: d["nodes"][1]["config"].update(action="trades.place"), "Not saved"),
    (lambda d: d["connections"].append({"from": "done", "to": "nowhere"}), "Not saved"),
])
def test_bad_edits_are_refused(url, wf, change, words):  # noqa: F811
    d = edited(wf)
    change(d)
    code, body = post(url, {"base_version": 1, "definition": d})
    assert code == 400 and words in body["error"], body
    assert wf.store.get("health-check")["version"] == 1


def test_a_running_workflow_must_stay_runnable(wf, api):  # noqa: F811
    wf.use("health_check", "workflow", "test")
    d = edited(wf)
    d["nodes"].insert(2, {"id": "think", "type": "agent.task", "name": "Think", "config": {}})
    d["connections"] = [c for c in d["connections"] if c["from"] != "aitos"] + [
        {"from": "aitos", "to": "think"}, {"from": "think", "to": "any_new"}]
    with pytest.raises(SaveRefused) as exc:
        wf.save_version("health-check", d, 1)
    assert "runs health_check" in str(exc.value)
    # The same draft saves fine once the job is back on its classic runner.
    wf.use("health_check", "classic", "test")
    assert wf.save_version("health-check", d, 1)["version"] == 2


def test_save_is_announced_on_discord(wf, discord):  # noqa: F811
    wf.save_version("health-check", edited(wf), 1)
    assert any("saved as version 2" in str(c[2]) for c in discord.calls)


def test_credential_values_are_refused_whatever_the_key(wf):  # noqa: F811
    for value in ("sk-" + "a" * 30, "https://discord.com/api/webhooks/1/abc", "ghp_" + "b" * 30, "Bearer " + "c" * 30):
        d = edited(wf)
        d["nodes"][3]["config"]["text"] = value
        with pytest.raises(SaveRefused) as exc:
            wf.save_version("health-check", d, 1)
        assert "nodes[3].config.text" in exc.value.problems[0]


def test_token_limits_are_not_mistaken_for_credentials(wf):  # noqa: F811
    d = edited(wf)
    d["nodes"].append({"id": "think", "type": "agent.task", "name": "Think", "config": {"max_tokens": 800}})
    d["connections"] = [c for c in d["connections"] if c["from"] != "discord"] + [
        {"from": "discord", "to": "think"}, {"from": "think", "to": "done"}]
    assert wf.save_version("health-check", d, 1)["version"] == 2


def test_bad_positions_are_refused(wf):  # noqa: F811
    d = edited(wf)
    d["layout"]["positions"]["discord"] = ["x", None]
    with pytest.raises(SaveRefused) as exc:
        wf.save_version("health-check", d, 1)
    assert any("positions" in p for p in exc.value.problems)


def test_a_new_builtin_never_overwrites_or_blocks_an_app_edit(wf):  # noqa: F811
    wf.save_version("health-check", edited(wf, "mine"), 1)
    builtin_v2 = dict(wf.store.get("health-check", 1), version=2, name="shipped v2")
    import json as _json
    import tempfile
    from pathlib import Path
    from switchboard.workflows.runner import Workflows
    with tempfile.TemporaryDirectory() as d:
        Path(d, "health-check.json").write_text(_json.dumps(builtin_v2))
        again = Workflows(wf.ctx, wf.store, builtin_dir=Path(d))
        assert again.seed() == []          # no crash, nothing overwritten
    assert wf.store.get("health-check")["name"] == "mine"


def test_a_garbled_content_length_is_refused(url):
    req = urllib.request.Request(url, method="POST", data=b"{}",
                                 headers={"Content-Type": "application/json", "X-Switch-Key": KEY, "Content-Length": "abc"})
    try:
        urllib.request.urlopen(req, timeout=5)
        code = 200
    except urllib.error.HTTPError as exc:
        code = exc.code
    assert code == 413
