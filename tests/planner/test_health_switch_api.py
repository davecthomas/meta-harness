"""Only a signed-in sysadmin may review the full inventory or put approved changes into effect."""

from collections.abc import Iterator
from unittest.mock import ANY, Mock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from meta_harness import errors
from meta_harness.health import preview, switch
from meta_harness.planner.health_switch_api import PATH

from .test_health_api import ROOT, _as, _serve
from .test_planner import Events, FakeTracker, migrated  # noqa: F401

pytestmark = pytest.mark.db


@pytest.fixture
def served() -> Iterator[tuple[TestClient, Events]]:
    events = Events()
    for client in _serve(FakeTracker(), events):
        yield client, events


@pytest.mark.parametrize("role", ["user", "muxxy_dev"])
@pytest.mark.parametrize("suffix", ["", "/report"])
def test_a_health_reader_cannot_see_private_repair_history(
    served: tuple[TestClient, Events], role: str, suffix: str
) -> None:
    client, _ = served
    assert client.get(PATH + suffix, headers=_as("lee@example.com", role)).status_code == 403


def test_a_service_has_no_authority_to_switch(served: tuple[TestClient, Events]) -> None:
    client, _ = served
    reply = client.post(PATH + "/apply", headers={"Authorization": "Bearer svc"}, json={"run_id": str(uuid4())})
    assert reply.status_code == 403


def test_a_preview_can_explain_a_refusal_without_saving_an_approval(served: tuple[TestClient, Events]) -> None:
    client, events = served
    reply = client.get(PATH, headers=ROOT)
    assert reply.status_code == 200, reply.text
    plan = reply.json()
    assert plan["refusal"] and plan["counts"]["problems"] >= 2
    assert client.get(PATH + "/report", headers=ROOT).status_code == 200
    approval = {"run_id": str(uuid4()), "digest": plan["digest"]}
    assert client.post(PATH + "/approve", headers=ROOT, json=approval).status_code == 409
    assert events.events == []


def test_review_needs_an_explicit_choice_and_uses_the_signed_in_actor(
    served: tuple[TestClient, Events], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = served
    resolve = Mock()
    monkeypatch.setattr(switch, "resolve", resolve)
    body = {"digest": "a" * 64, "identity": "issue:VL-123"}
    assert client.post(PATH + "/resolve", headers=ROOT, json=body).status_code == 422
    assert client.post(PATH + "/resolve", headers=ROOT, json={**body, "key": None}).status_code == 200
    resolve.assert_called_once_with(ANY, body["digest"], body["identity"], None, "root@example.com")


def test_only_a_committed_switch_refreshes_open_pages(
    served: tuple[TestClient, Events], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, events = served
    apply = Mock(side_effect=[errors.NotNow(preview.CHANGED), None])
    monkeypatch.setattr(switch, "apply", apply)
    run = uuid4()
    body = {"run_id": str(run)}
    assert client.post(PATH + "/apply", headers=ROOT, json=body).status_code == 409
    assert events.events == []
    assert client.post(PATH + "/apply", headers=ROOT, json=body).status_code == 200
    apply.assert_called_with(ANY, run, "root@example.com")
    assert [kind for kind, _ in events.events] == ["health_problem_changed"]
