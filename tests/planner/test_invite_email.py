"""The invite email's words are the sysadmin's to write in the console (planner/invite_email.py)."""

import pytest
from fastapi.testclient import TestClient

from meta_harness import db
from meta_harness.planner import invite_email
from meta_harness.planner.service import create_app

from .test_planner import OPERATOR, Events, FakeTasks, FakeTracker, _no_title, migrated, registry  # noqa: F401


def test_a_name_in_braces_muxxy_does_not_fill_in_is_refused_with_the_ones_it_does():
    assert invite_email.check(invite_email.SUBJECT, invite_email.BODY) == []
    # The email Muxxy ships with places the button and signs off with the inviter's first name.
    assert invite_email.BODY.rstrip().endswith("{button}\n\nHappy building!\n-{inviter-firstname}")
    [why] = invite_email.check("Hi", "From {invitor} to {email}")
    assert why == (
        "{invitor} is not a name Muxxy fills in. Use {inviter}, {inviter-firstname}, {email}, {link}, {button}, "
        "or take the braces out"
    )
    assert invite_email.check("two\nlines", "x") == ["the subject is one line: take the line break out"]
    assert any("the body is empty" in reason for reason in invite_email.check("Hi", "   "))


@pytest.fixture
def world():
    with db.connect(autocommit=True) as conn:
        conn.execute("DELETE FROM planner.invite_email")
    events = Events()
    app = create_app(
        events, FakeTracker(), FakeTasks(), operator_keys={"op-key": "dave@example.com"}, service_keys={"svc": "edge"},
        sweep_seconds=0, titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as client:
        yield client, events
    with db.connect(autocommit=True) as conn:
        conn.execute("DELETE FROM planner.invite_email")


@pytest.mark.db
def test_the_sysadmin_saves_their_own_words_and_can_go_back_to_the_ones_muxxy_ships_with(world):
    client, events = world
    shipped = client.get("/v1/admin/invite-email", headers=OPERATOR).json()
    assert shipped["shipped"] is True and shipped["subject"] == invite_email.SUBJECT
    assert shipped["body"] == invite_email.BODY and shipped["placeholders"] == [
        "inviter",
        "inviter-firstname",
        "email",
        "link",
        "button",
    ]

    saved = client.put(
        "/v1/admin/invite-email",
        json={"subject": " Welcome to Muxxy ", "body": "## Hello\n\nFrom {inviter}."},
        headers=OPERATOR,
    )

    assert saved.status_code == 200, saved.text
    assert saved.json()["shipped"] is False and saved.json()["saved_by"] == "dave@example.com"
    assert (saved.json()["subject"], saved.json()["body"]) == ("Welcome to Muxxy", "## Hello\n\nFrom {inviter}.\n")
    assert client.get("/v1/admin/invite-email", headers=OPERATOR).json()["body"] == "## Hello\n\nFrom {inviter}.\n"
    assert ("invite_email_changed", {"subject": "Welcome to Muxxy", "shipped": False}) in events.events

    back = client.delete("/v1/admin/invite-email", headers=OPERATOR).json()
    assert back["shipped"] is True and back["body"] == invite_email.BODY
    assert ("invite_email_changed", {"subject": invite_email.SUBJECT, "shipped": True}) in events.events
    # Going back when nothing is saved changes nothing and records nothing.
    before = len(events.events)
    client.delete("/v1/admin/invite-email", headers=OPERATOR)
    assert len(events.events) == before


@pytest.mark.db
def test_a_text_that_cannot_be_the_email_is_refused_and_a_user_who_is_not_an_admin_reads_it_and_changes_none(world):
    client, _ = world
    refused = client.put("/v1/admin/invite-email", json={"subject": "Hi", "body": "From {invitor}"}, headers=OPERATOR)
    assert refused.status_code == 422 and "{invitor} is not a name Muxxy fills in" in refused.json()["detail"]
    assert client.get("/v1/admin/invite-email", headers=OPERATOR).json()["shipped"] is True, "nothing was saved"

    user = {"Authorization": "Bearer svc", "X-MH-Actor": "pat@example.com", "X-MH-Role": "user"}
    assert client.get("/v1/admin/invite-email", headers=user).status_code == 200, "every invitee gets the email"
    assert client.put("/v1/admin/invite-email", json={"subject": "x", "body": "y"}, headers=user).status_code == 403
    assert client.delete("/v1/admin/invite-email", headers=user).status_code == 403
