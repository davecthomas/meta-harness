"""A console user reads and writes only the Jira projects that name them, through every planner route that reaches
one: the issue lists, the label counts, the pickers, a new goal, and a goal's sweep. Muxxy's own filing still
reaches the project it files in (owners.may_use_project, docs/technical-design.md, "Issue trackers")."""

import json
import uuid
from collections.abc import Iterator

import httpx
import pytest
from fastapi.testclient import TestClient

from meta_harness import owners
from meta_harness.planner.service import create_app
from meta_harness.trackers import Trackers
from meta_harness.trackers import registry as tracker_registry
from meta_harness.trackers.jira import JiraTracker, configured_site

from .test_goal_tracker import FakeGitHub
from .test_planner import Events, FakeTasks, _no_title, migrated, registry  # noqa: F401

pytestmark = pytest.mark.db

SITE = "https://example.atlassian.net"
REPO = "davecthomas/meta-harness"
ANA, BOB, ROOT = "ana@example.com", "bob@example.com", "root@example.com"


class Jira:
    """Jira, answering each method and path, with what the planner asked it."""

    def __init__(self, answers: dict) -> None:
        self.asked: list[tuple[str, str]] = []
        self.answers = answers

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked.append((request.method, request.url.path))
        return httpx.Response(200, json=self.answers.get((request.method, request.url.path), {}))


def issue(key: str) -> dict:
    fields = {"summary": "Fix it", "description": "", "labels": [], "updated": "2026-12-01T10:00:00.000+0000"}
    return {"key": key, "fields": {**fields, "status": {"name": "To Do", "statusCategory": {"key": "new"}}}}


def _as(who: str, role: str = "user") -> dict:
    return {"Authorization": "Bearer edge-key", "X-MH-Actor": who, "X-MH-Role": role}


def _settings(project: str) -> str:
    return json.dumps({"project": project})


@pytest.fixture
def world(monkeypatch) -> Iterator[tuple[TestClient, Jira, dict]]:
    """A planner whose Jira lists OPS, Bob's, and AN, Ana's, against a Jira that answers everything."""
    jira_settings = {
        "site": SITE,
        "default_project": "AN",
        "projects": {"OPS": {"people": [BOB]}, "AN": {"people": [ANA]}},
    }
    document = {"default": "jira", "trackers": {"github": {}, "jira": jira_settings}}
    monkeypatch.setattr(tracker_registry, "document", lambda: document)
    seen = {"values": [{"key": "AN", "name": "Ana"}, {"key": "OPS", "name": "Ops"}], "isLast": True}
    jira = Jira(
        {
            ("POST", "/rest/api/2/search/jql"): {"issues": [issue("OPS-1")], "isLast": True},
            ("GET", "/rest/api/2/project/search"): seen,
            ("GET", "/rest/api/2/user/assignable/search"): [{"accountId": "acct-1", "displayName": "Bob"}],
        }
    )
    adapter = JiraTracker("bot@example.com", "t", site=configured_site, transport=httpx.MockTransport(jira))
    app = create_app(
        Events(), Trackers([FakeGitHub(), adapter]), FakeTasks(), operator_keys={},
        service_keys={"edge-key": "edge"}, sweep_seconds=0, titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as client:
        yield client, jira, jira_settings


def _refused(answer: httpx.Response, project: str) -> None:
    assert answer.status_code == 403, answer.text
    detail = answer.json()["detail"]
    assert project in detail and "Configuration, Issue trackers, Jira" in detail, detail


def test_a_user_lists_no_issue_or_label_of_another_users_project(world):
    client, jira, _ = world

    _refused(client.get(f"/v1/repos/{REPO}/issues?tracker=jira&settings={_settings('OPS')}", headers=_as(ANA)), "OPS")
    _refused(client.get(f"/v1/labels?repo={REPO}&tracker=jira&settings={_settings('OPS')}", headers=_as(ANA)), "OPS")
    _refused(client.get(f"/v1/trackers/issues/list?repos={REPO}&tracker=jira&settings={_settings('OPS')}",
                        headers=_as(ANA)), "OPS")  # fmt: skip
    assert jira.asked == [], "no call reached Jira"

    # Bob reads his own project.
    mine = client.get(f"/v1/repos/{REPO}/issues?tracker=jira&settings={_settings('OPS')}", headers=_as(BOB))
    assert mine.status_code == 200 and [i["ref"] for i in mine.json()["issues"]] == ["jira:OPS-1"]


def test_a_user_makes_no_goal_in_another_users_project(world):
    client, jira, _ = world
    body = {"statement": "Fix bugs", "repos": [REPO], "label": f"mh:{uuid.uuid4().hex[:8]}", "start": False}

    _refused(client.post("/v1/goals", json={**body, "tracker_settings": {"project": "OPS"}}, headers=_as(ANA)), "OPS")
    assert jira.asked == []
    made = client.post("/v1/goals", json={**body, "tracker_settings": {"project": "AN"}}, headers=_as(ANA))
    assert made.status_code == 201, made.text


def test_a_user_is_offered_only_their_own_projects_and_reads_no_list_of_another_users(world):
    client, _, _ = world

    offered = client.get("/v1/trackers/jira/choices/project", headers=_as(ANA))
    assert [c["value"] for c in offered.json()["choices"]] == ["AN"]
    _refused(client.get("/v1/trackers/jira/choices/assignee?project=OPS", headers=_as(ANA)), "OPS")
    _refused(client.get("/v1/trackers/jira/choices/parent?project=OPS", headers=_as(ANA)), "OPS")
    # Every project of the site, and a project's own names, are for setting Jira up: an admin's.
    assert client.get("/v1/trackers/jira/choices/projects", headers=_as(ANA)).status_code == 403
    assert client.get("/v1/trackers/jira/choices/statuses?project=AN", headers=_as(ANA)).status_code == 403

    # An admin sets the trackers and System health up for the deployment, so their lists are the deployment's.
    every = client.get("/v1/trackers/jira/choices/projects", headers=_as(ROOT, "admin"))
    assert [c["value"] for c in every.json()["choices"]] == ["AN", "OPS"]
    assert client.get("/v1/trackers/jira/choices/assignee?project=OPS", headers=_as(ROOT, "admin")).status_code == 200


def test_a_goal_whose_owner_a_project_no_longer_names_reads_and_writes_nothing_there(world):
    client, jira, jira_settings = world
    body = {"statement": "Fix bugs", "repos": [REPO], "label": f"mh:{uuid.uuid4().hex[:8]}", "start": True}
    made = client.post("/v1/goals", json={**body, "tracker_settings": {"project": "AN"}}, headers=_as(ANA))
    assert made.status_code == 201, made.text
    goal = made.json()

    jira_settings["projects"]["AN"]["people"] = ["cy@example.com"]
    asked = len(jira.asked)
    swept = client.post(f"/v1/goals/{goal['id']}/sweep", headers=_as(ANA))

    assert swept.status_code == 200, swept.text
    assert any("AN" in error and "Configuration, Issue trackers, Jira" in error for error in swept.json()["errors"])
    assert len(jira.asked) == asked, "the sweep made no Jira call"
    client.post(f"/v1/goals/{goal['id']}/cancel", headers=_as(ANA))


def test_an_admins_file_issue_files_as_muxxys_own_work(monkeypatch):
    """System health files in its own project, which names no person: the admin who presses File issue asks Muxxy
    to file, so the tracker is reached as the deployment's work."""
    from meta_harness.health import filing

    from .test_health_api import ROOT as SYSADMIN
    from .test_health_api import _serve

    asked: list[str | None] = []

    async def file(signature, tracker, events, by, **how):
        asked.append(owners.asking())
        return {"ref": "jira:MUX-9", "url": "", "linked": False, "model": "", "usd_cost": "0"}

    monkeypatch.setattr(filing, "file", file)
    for client in _serve(Trackers([FakeGitHub()])):
        answer = client.post("/v1/sysadmin/health/sig-err/file", headers=SYSADMIN)
        assert answer.status_code == 200, answer.text
    assert asked == [None]
