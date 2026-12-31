# ruff: noqa: F811 - imported fixtures
"""A rollback restores the previous evaluator, not the authority of an earlier press."""

from collections.abc import Iterator
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from meta_harness import errors
from meta_harness.health import decision_store, rules, selection, store

from . import test_talk_actions as talk
from .test_health_api import ROOT, Filed, _limit_passed, client, comparison, filing_on, migrated  # noqa: F401
from .test_health_send import Tracker, _held, _issue, _needs, clean, world  # noqa: F401
from .test_planner import FakeTasks

pytestmark = pytest.mark.db
PATH = "/v1/sysadmin/health"
DISMISS = {"for": "day", "reason": "Checking the worker."}


def _rollback(conn: psycopg.Connection) -> UUID:
    run = uuid4()
    conn.execute("UPDATE planner.health_generation SET live='legacy', run_id=%s, switched_at=now()", (run,))
    _limit_passed()
    return run


@pytest.fixture(autouse=True)
def reset_run(conn: psycopg.Connection) -> Iterator[None]:
    yield
    conn.execute("UPDATE planner.health_generation SET run_id=NULL, switched_at=NULL")
    _limit_passed()


@pytest.mark.parametrize(
    ("method", "action", "fields"),
    [
        ("POST", "file", {}),
        ("POST", "send", {}),
        ("POST", "dismiss", DISMISS),
        ("POST", "undismiss", {}),
        ("PUT", "kind", {"kind": "setup"}),
    ],
)
def test_no_earlier_command_survives_rollback(
    comparison: TestClient, conn: psycopg.Connection, method: str, action: str, fields: dict[str, str]
) -> None:
    [fresh] = comparison.get(PATH, headers=ROOT).json()["problems"]
    _rollback(conn)
    previous = comparison.get(PATH, headers=ROOT).json()["problems"][0]
    _rollback(conn)
    url = f"{PATH}/sig-err/{action}"
    before = store._row(conn, "sig-err")
    unversioned = comparison.request(method, url, headers=ROOT, json=fields)
    trial = comparison.request(method, url, headers=ROOT, json={**fields, "selection": fresh["selection"]})
    stale = comparison.request(method, url, headers=ROOT, json={**fields, "selection": previous["selection"]})
    assert unversioned.status_code == trial.status_code == stale.status_code == 409
    assert unversioned.json()["detail"] == trial.json()["detail"] == stale.json()["detail"] == selection.CHANGED
    assert store._row(conn, "sig-err") == before


def test_rollback_checks_identity_revision_and_offered_action(conn: psycopg.Connection, client: TestClient) -> None:
    run = _rollback(conn)
    card = client.get(PATH, headers=ROOT).json()["problems"][0]
    command = selection.Command.model_validate(card)
    assert command.selection
    [member] = command.selection
    assert member.generation == str(run) and member.key == "sig-err"
    changed = selection.Command(selection=[member.model_copy(update={"episode": uuid4()})])
    with conn.transaction():
        assert selection.require(conn, "sig-err", command, "dismiss") == ["sig-err"]
        with pytest.raises(errors.NotNow):
            selection.require(conn, "sig-err", command, "send")
        with pytest.raises(errors.NotNow):
            selection.require(conn, "sig-err", changed, "kind")


def test_a_kind_choice_survives_display_counts_but_not_another_choice(
    conn: psycopg.Connection, client: TestClient
) -> None:
    _rollback(conn)
    card = client.get(PATH, headers=ROOT).json()["problems"][0]
    assert "kind" in card["buttons"]
    conn.execute("UPDATE planner.health_sighting SET count=count+1 WHERE signature='sig-err'")
    url = f"{PATH}/sig-err/kind"
    body = {"kind": "defect", "selection": card["selection"]}
    assert client.put(url, headers=ROOT, json=body).status_code == 200
    assert client.put(url, headers=ROOT, json=body).status_code == 409


def test_a_rollback_card_rechecks_membership_and_never_acts_on_a_subset(
    conn: psycopg.Connection, client: TestClient
) -> None:
    _rollback(conn)
    conn.execute("UPDATE planner.health_problem SET fix_at='config:repos' WHERE signature='sig-setup'")
    single = client.get(PATH, headers=ROOT).json()["problems"][1]
    conn.execute(
        "UPDATE planner.health_problem SET kind='setup', state='seen', fix_at='config:repos' WHERE signature='sig-err'"
    )
    url = f"{PATH}/sig-setup/dismiss"
    assert client.post(url, headers=ROOT, json={**DISMISS, "selection": single["selection"]}).status_code == 409
    [card] = client.get(PATH, headers=ROOT).json()["problems"]
    assert {item["key"] for item in card["selection"]} == {"sig-err", "sig-setup"}
    assert client.post(url, headers=ROOT, json={**DISMISS, "selection": card["selection"]}).status_code == 200
    assert store._row(conn, "sig-err")["state"] == store._row(conn, "sig-setup")["state"] == rules.DISMISSED


def test_a_quiet_choice_can_be_undone_without_changing_the_parallel_decision(
    conn: psycopg.Connection, comparison: TestClient
) -> None:
    _rollback(conn)
    before = decision_store.load(conn)
    store.dismiss(conn, "sig-err", "good", "Known issue", "root")
    conn.execute("UPDATE planner.health_problem SET last_seen=now()-interval '8 days' WHERE signature='sig-err'")
    [quiet] = comparison.get(PATH, headers=ROOT).json()["quiet"]
    body = {"selection": quiet["selection"]}
    assert comparison.post(f"{PATH}/sig-err/undismiss", headers=ROOT, json=body).status_code == 200
    assert store._row(conn, "sig-err")["state"] != rules.DISMISSED
    assert decision_store.load(conn) == before


def test_voice_keeps_the_original_rollback_selection_until_confirmation(
    conn: psycopg.Connection, filing_on: tuple[TestClient, Filed]
) -> None:
    client, tracker = filing_on
    conn.execute("UPDATE planner.health_problem SET message='queue stopped' WHERE signature='sig-err'")
    _rollback(conn)
    page = client.get(PATH, headers=ROOT).json()
    service, screen = talk.Reads({PATH: page}), talk.Screen()
    session = talk._session(service, talk.FILE_IT)
    screen.console.speaks("File the queue problem")
    question = talk._do(session, screen, id=talk.FILE_IT["id"], signature="queue")[0]["ask"]
    assert not service.calls
    _rollback(conn)
    screen.console.speaks("Yes")
    talk._do(session, screen, id=question["id"])
    [confirmed] = service.bodies
    assert confirmed == {"selection": page["problems"][0]["selection"]}
    url = f"{PATH}/sig-err/file"
    assert client.post(url, headers=ROOT, json=confirmed).status_code == 409
    assert not tracker.created


def test_needs_you_can_file_with_the_current_rollback_selection(
    conn: psycopg.Connection, filing_on: tuple[TestClient, Filed]
) -> None:
    client, tracker = filing_on
    conn.execute("UPDATE planner.health_problem SET priority='high' WHERE signature='sig-err'")
    _rollback(conn)
    [need] = [n for n in client.get("/v1/needs", headers=ROOT).json()["needs"] if n["action"] == "file_health_issue"]
    assert need["selection"] == client.get(PATH, headers=ROOT).json()["problems"][0]["selection"]
    url = f"{PATH}/sig-err/file"
    done = client.post(url, headers=ROOT, json={"selection": need["selection"]})
    assert done.status_code == 200, done.text
    assert len(tracker.created) == 1


def test_rollback_send_needs_the_current_issue_even_if_the_new_one_also_offers_send(
    conn: psycopg.Connection, world: tuple[TestClient, Tracker, FakeTasks], clean: None
) -> None:
    client, tracker, _ = world
    old, new = _issue(tracker), _issue(tracker)
    signature, _ = _held(issue_ref=old)
    _rollback(conn)
    [before] = client.get(PATH, headers=ROOT).json()["problems"]
    conn.execute("UPDATE planner.health_problem SET issue_ref=%s WHERE signature=%s", (new, signature))
    url = f"{PATH}/{signature}/send"
    assert client.post(url, headers=ROOT, json={"selection": before["selection"]}).status_code == 409
    [need] = _needs(client)
    assert need["selection"] == client.get(PATH, headers=ROOT).json()["problems"][0]["selection"]
    sent = client.post(url, headers=ROOT, json={"selection": need["selection"]})
    assert sent.status_code == 200, sent.text
    assert not tracker.issues[old].labels and tracker.issues[new].labels
