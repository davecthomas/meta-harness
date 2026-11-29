"""A user's own Jira sign-in (docs/specs/multi-user.md): set it, see it, remove it. Never a token back."""

import json
import uuid

import pytest
from fastapi.testclient import TestClient

from meta_harness import db, user_keys
from meta_harness.planner import user_keys_api, user_trackers
from meta_harness.planner.service import create_app
from meta_harness.trackers import jira
from meta_harness.trackers.base import TrackerError

from .test_planner import Events, FakeTasks, FakeTracker, _no_title, migrated, registry  # noqa: F401

pytestmark = pytest.mark.db
TOKEN = "ATATT3x" + "a1B2" * 12 + "WXYZ"


def _as(user: str) -> dict:
    return {"Authorization": "Bearer svc", "X-MH-Actor": user}


def _user(name: str) -> str:
    return f"{name}-{uuid.uuid4().hex[:6]}@example.com"


@pytest.fixture
def trackers(tmp_path, monkeypatch):
    """The planner with users' secrets kept as files."""
    monkeypatch.setenv(user_keys.SETTING, f"file:{tmp_path}")
    events = Events()
    app = create_app(
        events, FakeTracker(), FakeTasks(), operator_keys={}, service_keys={"svc": "console"}, sweep_seconds=0,
        titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as client:
        yield client, events, tmp_path
    user_trackers.forget()
    user_keys_api._standing.clear()
    user_keys.install(None)
    jira.signin_for = None


def test_a_user_sets_their_jira_account_and_reads_back_only_that_it_is_set(trackers):
    client, events, store = trackers
    ana = _user("ana")
    assert client.get("/v1/me/trackers", headers=_as(ana)).json()["jira"]["set"] is False

    saved = client.put("/v1/me/trackers/jira", json={"account": " Ana@Work.example ", "token": TOKEN}, headers=_as(ana))

    assert saved.status_code == 200, saved.text
    assert saved.json()["jira"] == {
        "set": True,
        "account": "ana@work.example",
        "hint": "WXYZ",
        "set_at": saved.json()["jira"]["set_at"],
    }
    assert TOKEN not in saved.text and TOKEN not in json.dumps(events.events), (
        "the token is never sent back or recorded"
    )
    assert (store / "meta-harness" / user_keys.credential_ref(ana, "jira")).read_text() == TOKEN
    assert ("user_tracker_set", {"tracker": "jira"}) in events.events


def test_work_for_a_user_signs_in_to_jira_as_them_and_another_users_work_does_not(trackers):
    client, _, _ = trackers
    ana, bo = _user("ana"), _user("bo")
    client.put("/v1/me/trackers/jira", json={"account": "ana@work.example", "token": TOKEN}, headers=_as(ana))
    mine = user_trackers.signin(user_keys_api.standing)

    with user_keys.paying_for(ana):
        assert mine() == ("ana@work.example", TOKEN)
    assert mine() is None, "the deployment's own work: the deployment's account"
    with user_keys.paying_for(bo), pytest.raises(TrackerError, match="has not connected a Jira account"):
        mine()


def test_an_admin_with_no_jira_account_of_their_own_uses_the_deployments(trackers):
    admin = _user("admin")
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.console_user (email, role, status, invited_by) VALUES (%s, 'admin', 'active', 'test')",
            (admin,),
        )
    with user_keys.paying_for(admin):
        assert user_trackers.signin(user_keys_api.standing)() is None


def test_the_jira_adapter_signs_in_with_what_it_is_told_and_with_the_deployments_otherwise(monkeypatch):
    adapter = jira.JiraTracker(email="deploy@example.com", token="deploy-token")
    monkeypatch.setattr(jira, "signin_for", lambda: ("ana@work.example", "her-token"))
    assert adapter._signed_in_as() == ("ana@work.example", "her-token")
    monkeypatch.setattr(jira, "signin_for", lambda: None)
    assert adapter._signed_in_as() == ("deploy@example.com", "deploy-token")
    monkeypatch.setattr(jira, "signin_for", None)
    assert adapter._signed_in_as() == ("deploy@example.com", "deploy-token")


def test_removing_a_jira_account_takes_its_token_out_of_the_store(trackers):
    client, events, store = trackers
    ana = _user("ana")
    client.put("/v1/me/trackers/jira", json={"account": "ana@work.example", "token": TOKEN}, headers=_as(ana))

    gone = client.delete("/v1/me/trackers/jira", headers=_as(ana))

    assert gone.status_code == 200 and gone.json()["jira"]["set"] is False
    assert not (store / "meta-harness" / user_keys.credential_ref(ana, "jira")).exists()
    assert ("user_tracker_removed", {"tracker": "jira"}) in events.events
    assert client.delete("/v1/me/trackers/jira", headers=_as(ana)).status_code == 200, "already removed"


def test_an_account_that_is_not_an_address_and_a_token_that_is_not_one_each_say_what_to_do(trackers):
    client, _, _ = trackers
    ana = _user("ana")
    bad = client.put("/v1/me/trackers/jira", json={"account": "ana", "token": TOKEN}, headers=_as(ana))
    assert bad.status_code == 422 and "its email address" in bad.json()["detail"]
    short = client.put("/v1/me/trackers/jira", json={"account": "ana@work.example", "token": "x y"}, headers=_as(ana))
    assert short.status_code == 422 and "paste the whole key" in short.json()["detail"]


def test_a_model_key_is_never_read_back_by_this_service(tmp_path, monkeypatch):
    monkeypatch.setenv(user_keys.SETTING, f"file:{tmp_path}")
    with pytest.raises(user_keys.KeyError_, match="read only by the gateway"):
        user_keys.read("ana@example.com", "anthropic")
