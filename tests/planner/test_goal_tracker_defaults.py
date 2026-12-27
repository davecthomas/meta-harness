# Created by Muxxy in run t-c1b96d10e94a:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""A goal created with no form (a spoken create) starts with the tracker settings the person left out."""

import uuid
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from meta_harness import acting, github_user
from meta_harness.planner import reach, repo_pick, watch
from meta_harness.planner.service import create_app
from meta_harness.trackers import Trackers

from .test_goal_tracker import REPO, FakeGitHub, FakeJira, world  # noqa: F401
from .test_owners import _as, _user
from .test_planner import OPERATOR, Events, FakeTasks, _no_title, migrated, registry  # noqa: F401

pytestmark = pytest.mark.db


@pytest.fixture
def jira(world):  # noqa: F811
    """Jira with a default project, as GET /v1/trackers lists it."""
    client, _, jira, _, document = world
    document["trackers"]["jira"] = {
        "site": "https://example.atlassian.net",
        "default_project": "VL",
        "projects": {"VL": {}, "OPS": {}},
    }
    return client, jira


def _post(client, **fields):
    body = {"statement": "Fix bugs", "start": False, **fields}
    if "watch" in fields:
        body["statement"] = watch.statement(fields["label"])
    return client.post("/v1/goals", json=body, headers=OPERATOR)


def test_a_goal_with_no_tracker_settings_gets_jiras_default_project(jira):
    client, _ = jira
    made = _post(client, tracker="jira", repos=[REPO], label="mh:defaults")
    assert made.status_code == 201, made.text
    assert made.json()["tracker_settings"] == {"project": "VL"}


def test_a_project_named_in_the_body_wins_over_the_default(jira):
    client, _ = jira
    made = _post(client, tracker="jira", repos=[REPO], label="mh:named", tracker_settings={"project": "OPS"})
    assert made.status_code == 201, made.text
    assert made.json()["tracker_settings"] == {"project": "OPS"}


def test_a_watching_jira_goal_with_a_label_saves_with_no_repos(jira):
    client, _ = jira
    label = f"mh:watching-{uuid.uuid4().hex[:8]}"
    made = _post(client, tracker="jira", label=label, watch={"repos": []}, max_usd="20")
    assert made.status_code == 201, made.text
    goal = made.json()
    assert goal["tracker_settings"] == {"project": "VL"} and goal["repos"] == []


def test_a_goal_with_a_jira_ref_and_no_repos_saves_with_the_repos_muxxy_picks(jira, monkeypatch):
    _, fake = jira
    ref = fake.add_key("VL-1523", [])
    monkeypatch.setattr(github_user, "settings", lambda: object())
    monkeypatch.setattr(acting, "connected", lambda who: True)
    monkeypatch.setattr(acting, "set_for", lambda goal_id, who: None)

    async def offered(who, transport=None):
        return {"repos": [{"name": REPO, "access": "write", "pushed_at": "2026-01-01"}]}

    async def ask(who, job, model, system, prompt, schema, **more):
        return SimpleNamespace(
            data={"repos": [{"name": REPO, "reason": "It holds the issue."}]}, model=model, usd="0", raw={}
        )

    monkeypatch.setattr(reach, "offered", offered)
    monkeypatch.setattr(repo_pick.ai, "ask", ask)
    app = create_app(
        Events(), Trackers([FakeGitHub(), fake]), FakeTasks(), operator_keys={"op-key": "dave@example.com"},
        service_keys={"svc": "console"}, sweep_seconds=0, titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as console:
        made = console.post(
            "/v1/goals", json={"statement": "Fix it", "refs": [ref], "start": False}, headers=_as(_user("ana"))
        )
    assert made.status_code == 201, made.text
    goal = made.json()
    assert goal["repos"] == [REPO] and goal["tracker_settings"] == {"project": "VL"}
