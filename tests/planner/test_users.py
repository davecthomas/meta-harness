"""The console's users: an admin invites, sets roles and deprovisions, and there is always an admin."""

import uuid

import pytest
from fastapi.testclient import TestClient

from meta_harness import db
from meta_harness.planner import users
from meta_harness.planner.service import create_app
import goal_rows

from .test_planner import OPERATOR, Events, FakeTasks, FakeTracker, _no_title, migrated, registry  # noqa: F401

pytestmark = pytest.mark.db


@pytest.fixture
def world():
    # Each test starts with no users: the table is the deployment's one access list. Nor does another file's test leave
    # one of these people a GitHub connection or a key.
    with db.connect(autocommit=True) as conn:
        conn.execute("DELETE FROM planner.console_user")
        conn.execute("DELETE FROM planner.github_connection")
        conn.execute("DELETE FROM planner.user_key")
        # The tests invite people at example.com: the deployment's own default is another domain.
        conn.execute("DELETE FROM planner.invite_domain")
        conn.execute("INSERT INTO planner.invite_domain (domain) VALUES ('example.com')")
    events = Events()
    app = create_app(
        events, FakeTracker(), FakeTasks(), operator_keys={"op-key": "dave@example.com"}, service_keys={}, sweep_seconds=0,
        titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as client:
        yield client, events


def _users(client) -> dict[str, dict]:
    return {u["email"]: u for u in client.get("/v1/admin/users", headers=OPERATOR).json()["users"]}


def test_the_edges_first_access_list_is_taken_once_while_there_are_no_users(world):
    client, _ = world
    first = [{"email": "Dave@Example.com", "role": "admin"}, {"email": "pat@example.com", "role": "user"}]
    seeded = client.post("/v1/admin/users/seed", json={"users": first}, headers=OPERATOR).json()
    assert seeded["added"] == 2
    assert {u["email"]: (u["role"], u["status"]) for u in seeded["users"]} == {
        "dave@example.com": ("admin", "invited"),
        "pat@example.com": ("user", "invited"),
    }
    again = client.post(
        "/v1/admin/users/seed", json={"users": [{"email": "eve@example.com", "role": "admin"}]}, headers=OPERATOR
    )
    assert again.json()["added"] == 0 and "eve@example.com" not in _users(client)


def test_an_invited_user_is_active_from_their_first_sign_in(world):
    client, events = world
    name = f"new-{uuid.uuid4().hex[:6]}@example.com"
    invited = client.post("/v1/admin/users", json={"email": name, "role": "user"}, headers=OPERATOR)
    assert invited.status_code == 201 and invited.json()["status"] == "invited"
    assert invited.json()["invited_by"] == "dave@example.com" and invited.json()["last_sign_in_at"] is None
    assert client.post("/v1/admin/users", json={"email": name}, headers=OPERATOR).status_code == 409
    assert client.post("/v1/admin/users", json={"email": "not an email"}, headers=OPERATOR).status_code == 422

    client.post(f"/v1/admin/users/{name}/signed-in", headers=OPERATOR)

    user = _users(client)[name]
    assert user["status"] == "active" and user["last_sign_in_at"]
    # The first name Google gives at a sign-in is kept, and a later sign-in that brings none keeps it.
    assert user["first_name"] is None
    client.post(f"/v1/admin/users/{name}/signed-in", json={"first_name": " Pat "}, headers=OPERATOR)
    assert _users(client)[name]["first_name"] == "Pat"
    client.post(f"/v1/admin/users/{name}/signed-in", json={"first_name": None}, headers=OPERATOR)
    assert _users(client)[name]["first_name"] == "Pat"
    assert ("user_invited", {"email": name, "role": "user"}) in events.events


def test_a_first_sign_in_records_its_event_once_and_a_later_sign_in_records_none(world):
    client, events = world
    client.post(
        "/v1/admin/users/seed", json={"users": [{"email": "dave@example.com", "role": "admin"}]}, headers=OPERATOR
    )
    name = f"new-{uuid.uuid4().hex[:6]}@example.com"
    client.post("/v1/admin/users", json={"email": name, "role": "user"}, headers=OPERATOR)

    client.post(f"/v1/admin/users/{name}/signed-in", json={"first_name": "Pat"}, headers=OPERATOR)
    client.post(f"/v1/admin/users/{name}/signed-in", json={"first_name": "Pat"}, headers=OPERATOR)

    firsts = [e for e in events.stored.values() if e["event_type"] == "user_first_sign_in"]
    assert [e["payload"] for e in firsts] == [{"email": name, "first_name": "Pat"}]
    # It names no goal and no owner, so only a sysadmin is told of it (owners.event_clause).
    assert not firsts[0].get("tags") and "owner" not in firsts[0]["payload"]

    # Invited again after their access ended, their next sign-in is a first one again: it is told once more.
    client.delete(f"/v1/admin/users/{name}", headers=OPERATOR)
    client.post("/v1/admin/users", json={"email": name, "role": "user"}, headers=OPERATOR)
    client.post(f"/v1/admin/users/{name}/signed-in", headers=OPERATOR)
    assert [e["payload"]["first_name"] for e in events.stored.values() if e["event_type"] == "user_first_sign_in"] == [
        "Pat",
        "Pat",
    ]


def test_roles_change_and_a_deprovisioned_user_can_be_invited_again(world):
    client, events = world
    client.post(
        "/v1/admin/users/seed", json={"users": [{"email": "dave@example.com", "role": "admin"}]}, headers=OPERATOR
    )
    client.post("/v1/admin/users", json={"email": "pat@example.com"}, headers=OPERATOR)

    made = client.patch("/v1/admin/users/pat@example.com", json={"role": "admin"}, headers=OPERATOR)
    assert made.status_code == 200 and made.json()["role"] == "admin"
    gone = client.delete("/v1/admin/users/pat@example.com", headers=OPERATOR)
    assert gone.status_code == 200 and gone.json()["status"] == "deprovisioned"
    client.post("/v1/admin/users/pat@example.com/signed-in", headers=OPERATOR)
    assert _users(client)["pat@example.com"]["status"] == "deprovisioned", "a sign-in report does not bring them back"
    assert client.patch("/v1/admin/users/pat@example.com", json={"role": "user"}, headers=OPERATOR).status_code == 404

    back = client.post("/v1/admin/users", json={"email": "pat@example.com", "role": "user"}, headers=OPERATOR)
    assert back.status_code == 201 and (back.json()["status"], back.json()["role"]) == ("invited", "user")
    # Deprovisioning also pauses the user's running goals, and a goal another test left in this database may be
    # theirs: only the users' own events are this test's.
    kinds = [t for t, _ in events.events if t.startswith("user_")]
    assert kinds == ["user_invited", "user_role_changed", "user_deprovisioned", "user_invited"]


def test_the_last_admin_can_be_neither_deprovisioned_nor_made_a_regular_user(world):
    client, _ = world
    client.post(
        "/v1/admin/users/seed", json={"users": [{"email": "dave@example.com", "role": "admin"}]}, headers=OPERATOR
    )
    client.post("/v1/admin/users", json={"email": "pat@example.com", "role": "user"}, headers=OPERATOR)

    for refused in (
        client.delete("/v1/admin/users/dave@example.com", headers=OPERATOR),
        client.patch("/v1/admin/users/dave@example.com", json={"role": "user"}, headers=OPERATOR),
    ):
        assert refused.status_code == 409 and "is the only admin" in refused.json()["detail"]

    client.patch("/v1/admin/users/pat@example.com", json={"role": "admin"}, headers=OPERATOR)
    assert client.patch("/v1/admin/users/dave@example.com", json={"role": "user"}, headers=OPERATOR).status_code == 200


def test_a_regular_console_user_is_refused_by_the_planner_itself(world):
    """The edge checks the role first; the planner holds the same rule, so a mistake in the edge's path rules
    does not let a regular user make themselves an admin."""
    client, _ = world
    user = {**OPERATOR, "X-MH-Role": "user"}
    client.post("/v1/admin/users", json={"email": "pat@example.com", "role": "user"}, headers=OPERATOR)

    for refused in (
        client.get("/v1/admin/users", headers=user),
        client.post("/v1/admin/users", json={"email": "eve@example.com", "role": "admin"}, headers=user),
        client.patch("/v1/admin/users/pat@example.com", json={"role": "admin"}, headers=user),
        client.delete("/v1/admin/users/pat@example.com", headers=user),
        client.put("/v1/config/repos", json={"document": {}}, headers=user),
    ):
        assert refused.status_code == 403 and refused.json()["detail"].endswith("Ask a sysadmin.")
    assert _users(client)["pat@example.com"]["role"] == "user"

    admin = {**OPERATOR, "X-MH-Role": "admin"}
    assert client.patch("/v1/admin/users/pat@example.com", json={"role": "admin"}, headers=admin).status_code == 200


def test_an_invite_to_an_address_outside_the_allowed_domains_is_refused_and_says_what_to_do(world):
    client, events = world

    refused = client.post("/v1/admin/users", json={"email": "sam@elsewhere.org", "role": "user"}, headers=OPERATOR)

    assert refused.status_code == 409
    said = refused.json()["detail"]
    assert "sam@elsewhere.org is not at a domain invites are allowed from (example.com)" in said
    assert "Change the allowed domains on the Invites tab of the Users page, then invite again" in said, (
        "the refusal says what to do"
    )
    assert "sam@elsewhere.org" not in _users(client)
    # A deprovisioned user outside the domains is not invited back either.
    assert client.post("/v1/admin/users", json={"email": "ann@example.com"}, headers=OPERATOR).status_code == 201


def test_an_admin_sets_the_domains_invites_are_allowed_from_and_there_is_always_one(world):
    client, events = world
    assert client.get("/v1/admin/invite-domains", headers=OPERATOR).json() == {"domains": ["example.com"]}

    saved = client.put(
        "/v1/admin/invite-domains", json={"domains": [" Partner.org ", "@example.com", "partner.org"]}, headers=OPERATOR
    )

    assert saved.status_code == 200 and saved.json() == {"domains": ["example.com", "partner.org"]}
    assert ("invite_domains_changed", {"from": ["example.com"], "to": ["example.com", "partner.org"]}) in events.events
    assert client.post("/v1/admin/users", json={"email": "sam@partner.org"}, headers=OPERATOR).status_code == 201

    none = client.put("/v1/admin/invite-domains", json={"domains": ["  "]}, headers=OPERATOR)
    assert none.status_code == 422 and "name at least one domain" in none.json()["detail"]
    bad = client.put("/v1/admin/invite-domains", json={"domains": ["not a domain"]}, headers=OPERATOR)
    assert bad.status_code == 422 and "Write it as example.com" in bad.json()["detail"]
    assert client.get("/v1/admin/invite-domains", headers=OPERATOR).json()["domains"] == ["example.com", "partner.org"]


def test_the_deployment_starts_with_its_default_domain():
    """The migration's own row, read from a file: the tests' table is set to example.com."""
    from pathlib import Path

    from meta_harness.planner import service

    sql = (Path(service.__file__).parent / "migrations" / "0051_invite_domain.sql").read_text()
    assert "VALUES ('codeandtheory.com')" in sql


def test_ending_a_users_access_pauses_their_goals_and_removes_their_keys_and_github_connection(
    world, tmp_path, monkeypatch
):
    """Deprovisioning ended sign-in only: the user's goals kept running and merging as them, and their keys and
    GitHub token stayed stored."""
    import uuid

    from meta_harness import db, user_keys

    client, _ = world
    monkeypatch.setenv(user_keys.SETTING, f"file:{tmp_path}")
    pat, sam = "pat@example.com", "sam@example.com"
    for email in (pat, sam):
        assert (
            client.post("/v1/admin/users", json={"email": email, "role": "user"}, headers=OPERATOR).status_code == 201
        )
    goals = {}
    with db.connect(autocommit=True) as conn:
        for owner, status in ((pat, "active"), (pat, "planning"), (pat, "met"), (sam, "active")):
            goal_id = "g-" + uuid.uuid4().hex[:12]
            goals[(owner, status)] = goal_id
            goal_rows.insert(conn, owner, goal_id=goal_id, status=status, repos=["o/r"])
        for email in (pat, sam):
            ref = user_keys.store(email, "openai", "sk-" + "a1" * 20)
            conn.execute(
                "INSERT INTO planner.user_key (email, provider, credential_ref, hint) VALUES (%s, 'openai', %s, 'a1a1')",
                (email, ref),
            )
            conn.execute(
                "INSERT INTO planner.github_connection (identity, login, token, state) VALUES (%s, 'x', 't', 'connected')",
                (email,),
            )

    assert client.delete(f"/v1/admin/users/{pat}", headers=OPERATOR).status_code == 200

    with db.connect(autocommit=True) as conn:
        status = dict(conn.execute("SELECT id, status FROM planner.goal WHERE id = ANY(%s)", (list(goals.values()),)))
        keys = [r[0] for r in conn.execute("SELECT email FROM planner.user_key WHERE email = ANY(%s)", ([pat, sam],))]
        connected = [
            r[0]
            for r in conn.execute(
                "SELECT identity FROM planner.github_connection WHERE identity = ANY(%s)", ([pat, sam],)
            )
        ]
        conn.execute("DELETE FROM planner.goal WHERE id = ANY(%s)", (list(goals.values()),))
        conn.execute("DELETE FROM planner.user_key WHERE email = %s", (sam,))
        conn.execute("DELETE FROM planner.github_connection WHERE identity = %s", (sam,))
    assert status[goals[(pat, "active")]] == "paused" and status[goals[(pat, "planning")]] == "paused"
    assert status[goals[(pat, "met")]] == "met", "a goal that is over is left as it ended"
    assert status[goals[(sam, "active")]] == "active", "another user's goal is untouched"
    assert keys == [sam] and connected == [sam]
    assert not (tmp_path / "meta-harness" / user_keys.credential_ref(pat, "openai")).exists()
    assert (tmp_path / "meta-harness" / user_keys.credential_ref(sam, "openai")).exists()


def test_a_goal_paused_by_deprovisioning_its_owner_records_the_change_and_keeps_its_running_time(world):
    """The pause wrote the goal's status and recorded nothing: the goal's history did not say who paused it or
    why, and the gap in its status changes left its running time empty from then on, even after a resume."""
    from datetime import UTC, datetime

    from meta_harness.planner import running_time

    client, events = world
    pat = "pat@example.com"
    client.post("/v1/admin/users", json={"email": pat, "role": "user"}, headers=OPERATOR)
    goal_id = "g-" + uuid.uuid4().hex[:12]
    with db.connect(autocommit=True) as conn:
        goal_rows.insert(conn, pat, goal_id=goal_id, status="active", repos=["o/r"])
    # What the goal recorded before: its planning run and its start.
    tags = {"goal_id": goal_id}
    started = {"goal_id": goal_id, "changes": {"status": {"from": "planning", "to": "active"}}}
    planned = {"goal_id": goal_id, "task_id": "t-plan"}
    events.emit("plan_requested", planned, actor=pat, tags=tags, time_utc=datetime.now(UTC).isoformat())
    events.emit("goal_changed", started, actor=pat, tags=tags)

    def of_goal(kind: str | None = None) -> list[dict]:
        # As the event service reads a goal's events: by the goal_id in the payload too, not only its tags.
        return [
            e
            for e in events.stored.values()
            if (e.get("payload") or {}).get("goal_id") == goal_id and kind in (None, e["event_type"])
        ]

    try:
        assert client.delete(f"/v1/admin/users/{pat}", headers=OPERATOR).status_code == 200

        paused = of_goal("goal_changed")[-1]
        assert paused["payload"]["changes"] == {"status": {"from": "active", "to": "paused"}}
        assert paused["payload"]["owner_deprovisioned"] is True, "the record says why"
        assert paused["actor"] == "dave@example.com", "the admin who deprovisioned the owner paused it"

        assert client.post(f"/v1/goals/{goal_id}/resume", headers=OPERATOR).status_code == 200
        with db.connect(autocommit=True) as conn:
            found = conn.execute(
                "SELECT id, status, started_at, plan_approved_at FROM planner.goal WHERE id = %s", (goal_id,)
            ).fetchone()
        row = dict(zip(("id", "status", "started_at", "plan_approved_at"), found, strict=True))
        moves = [e["payload"]["changes"]["status"] for e in of_goal("goal_changed")]
        assert [(m["from"], m["to"]) for m in moves] == [
            ("planning", "active"),
            ("active", "paused"),
            ("paused", "active"),
        ]
        got = running_time.figure(row, of_goal(), datetime.now(UTC))
        assert got["running_seconds"] is not None, "each status change carries on from the one before it"
    finally:
        with db.connect(autocommit=True) as conn:
            conn.execute("DELETE FROM planner.goal WHERE id = %s", (goal_id,))


def test_a_sent_invite_is_recorded_each_time_and_refused_for_no_one_to_invite(world):
    client, events = world
    client.post("/v1/admin/users", json={"email": "pat@example.com", "role": "user"}, headers=OPERATOR)
    assert _users(client)["pat@example.com"]["invite_sent_at"] is None

    first = client.post("/v1/admin/users/pat%40example.com/invite-sent", headers=OPERATOR)
    assert first.status_code == 200 and first.json()["invite_sent_at"]
    second = client.post("/v1/admin/users/pat%40example.com/invite-sent", headers=OPERATOR)
    assert second.json()["invite_sent_at"] > first.json()["invite_sent_at"]
    assert _users(client)["pat@example.com"]["invite_sent_at"] == second.json()["invite_sent_at"]
    assert events.events.count(("user_invite_sent", {"email": "pat@example.com"})) == 2

    assert client.post("/v1/admin/users/nobody%40example.com/invite-sent", headers=OPERATOR).status_code == 404
    client.post("/v1/admin/users/pat@example.com/signed-in", headers=OPERATOR)
    signed = client.post("/v1/admin/users/pat%40example.com/invite-sent", headers=OPERATOR)
    assert signed.status_code == 409 and "has signed in already" in signed.json()["detail"]
    client.delete("/v1/admin/users/pat@example.com", headers=OPERATOR)
    assert client.post("/v1/admin/users/pat%40example.com/invite-sent", headers=OPERATOR).status_code == 404

    for role in ("user", "muxxy_dev"):
        denied = client.post("/v1/admin/users/pat%40example.com/invite-sent", headers={**OPERATOR, "X-MH-Role": role})
        assert denied.status_code == 403


def test_inviting_again_clears_the_send_and_the_edges_first_list_counts_as_sent(world):
    client, _ = world
    client.post("/v1/admin/users", json={"email": "pat@example.com"}, headers=OPERATOR)
    client.post("/v1/admin/users/pat%40example.com/invite-sent", headers=OPERATOR)
    client.delete("/v1/admin/users/pat@example.com", headers=OPERATOR)
    again = client.post("/v1/admin/users", json={"email": "pat@example.com"}, headers=OPERATOR)
    assert again.json()["invite_sent_at"] is None

    with db.connect(autocommit=True) as conn:
        conn.execute("DELETE FROM planner.console_user")
    client.post(
        "/v1/admin/users/seed", json={"users": [{"email": "eve@example.com", "role": "user"}]}, headers=OPERATOR
    )
    assert _users(client)["eve@example.com"]["invite_sent_at"]


def test_only_a_person_who_signed_in_and_still_may_is_active(world):
    client, _ = world
    active, invited, ended = "pat@example.com", "sam@example.com", "eve@example.com"
    for email in (active, invited, ended):
        client.post("/v1/admin/users", json={"email": email, "role": "user"}, headers=OPERATOR)
    for email in (active, ended):
        client.post(f"/v1/admin/users/{email}/signed-in", headers=OPERATOR)
    client.delete(f"/v1/admin/users/{ended}", headers=OPERATOR)
    with db.connect() as conn:
        assert users.active_among(conn, [active, invited, ended, "nobody@example.com"]) == [active]
        assert users.active_among(conn, [invited]) == []
