"""Every GitHub repo shows as a project in the app; projects with jobs come first."""

import io
import json
import urllib.error

from switchboard.github import RepoList
from switchboard.jobs import BY_NAME
from switchboard.scheduler import Runner
from switchboard.status import snapshot

REPOS = [
    {"name": "Calander-app", "description": "Calendar", "html_url": "https://github.com/o/Calander-app",
     "private": False, "pushed_at": "2026-12-14T06:07:05Z", "owner": {"login": "o"}},
    {"name": "AI-TOS", "description": None, "html_url": "https://github.com/o/AI-TOS",
     "private": True, "pushed_at": "2026-12-14T05:45:23Z", "owner": {"login": "o"}},
    {"name": "clock-app", "description": "", "html_url": "https://github.com/o/clock-app",
     "private": False, "pushed_at": "2026-11-30T08:23:49Z", "owner": {"login": "o"}},
    {"name": "Old", "archived": True, "owner": {"login": "o"}},
    {"name": "Someone-elses", "owner": {"login": "x"}},
]


class Res(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def opener(payload, seen=None):
    def _open(req, timeout):
        if seen is not None:
            seen.append(req)
        if isinstance(payload, Exception):
            raise payload
        return Res(json.dumps(payload).encode())
    return _open


def test_repo_list_reads_public_repos_without_a_token():
    seen = []
    repos = RepoList("o", opener=opener(REPOS, seen))
    repos.fetch()
    names = [r["name"] for r in repos.current()[0]]
    assert names == ["Calander-app", "AI-TOS", "clock-app"]
    assert seen[0].full_url.startswith("https://api.github.com/users/o/repos")
    assert seen[0].get_header("Authorization") is None


def test_repo_list_uses_the_token_for_private_repos_and_keeps_the_last_list_on_failure():
    seen = []
    repos = RepoList("o", token="tok", opener=opener(REPOS, seen))
    repos.fetch()
    assert "/user/repos" in seen[0].full_url and seen[0].get_header("Authorization") == "Bearer tok"
    repos._open = opener(urllib.error.URLError("down"))
    repos.fetch()
    listed, error = repos.current()
    assert len(listed) == 3 and "GitHub" in error


def test_status_lists_every_repo_as_a_project_with_ai_tos_first(ctx, store):
    r = Runner(ctx, store, {n: False for n in BY_NAME})
    r.repos = RepoList("o", opener=opener(REPOS))
    r.repos.fetch()
    r.repos._next_try = float("inf")
    snap = snapshot(r)
    ids = [p["id"] for p in snap["projects"]]
    assert ids == ["ai-tos", "calander-app", "clock-app"]
    ai = snap["projects"][0]
    assert ai["name"] == "AI-TOS" and ai["jobs"] == len(BY_NAME) and ai["url"].endswith("/AI-TOS")
    cal = snap["projects"][1]
    assert cal["jobs"] == 0 and cal["about"] == "Calendar" and cal["private"] is False
    assert snap["repos_error"] is None


def test_status_still_lists_configured_projects_when_github_is_unreachable(ctx, store):
    r = Runner(ctx, store, {n: False for n in BY_NAME})
    r.repos = RepoList("o", opener=opener(urllib.error.URLError("down")))
    r.repos.fetch()
    r.repos._next_try = float("inf")
    snap = snapshot(r)
    assert [p["id"] for p in snap["projects"]] == ["ai-tos"]
    assert "GitHub" in snap["repos_error"]
