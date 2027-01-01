"""The apps a person connected to Muxxy (planner/connections.py, docs/specs/connect-apps.md): a code works once and
for a minute, a refresh token is replaced at each use, and a person's apps make at most ten goals a day."""

import threading
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from meta_harness import db
from meta_harness.planner import connections
from meta_harness.planner.service import create_app

from .test_planner import Events, FakeTasks, FakeTracker, _no_title, migrated, registry  # noqa: F401

pytestmark = pytest.mark.db

SERVICE = {"Authorization": "Bearer svc"}
ROOT = "root@example.com"
# The hash of the client id each connection here is made with.
APP = "a" * 64


def _as(who: str, role: str = "user") -> dict[str, str]:
    return {**SERVICE, "X-MH-Actor": who, "X-MH-Role": role}


def _person(name: str = "ana") -> str:
    return f"{name}-{uuid.uuid4().hex[:6]}@example.com"


def _hash() -> str:
    return uuid.uuid4().hex * 2


@pytest.fixture
def conn(migrated: Any) -> Iterator[Any]:  # noqa: F811
    with db.connect(autocommit=True) as found:
        yield found


@pytest.fixture
def http(migrated: Any) -> Iterator[TestClient]:  # noqa: F811
    with db.connect(autocommit=True) as found:
        found.execute("DELETE FROM planner.console_user")
        found.execute("DELETE FROM planner.invite_domain")
        found.execute("INSERT INTO planner.invite_domain (domain) VALUES ('example.com')")
    events = Events()
    app = create_app(
        events, FakeTracker(), FakeTasks(), operator_keys={}, service_keys={"svc": "console"}, sweep_seconds=0,
        titler=_no_title,
    )  # fmt: skip
    app.state.events = events
    with TestClient(app) as client:
        yield client


def _move(conn: Any, connection: str, **back: str) -> None:
    """Moves the clock for one connection: each named time goes back by the interval given."""
    for column, interval in back.items():
        assert column in ("created_at", "redeemed_at", "last_used_at", "rotated_at")
        conn.execute(
            f"UPDATE planner.app_connection SET {column} = {column} - %s::interval WHERE id = %s",  # noqa: S608
            (interval, connection),
        )


def _row(conn: Any, connection: str) -> dict[str, Any]:
    found = conn.execute(
        "SELECT refresh_hash, previous_hash, ended_at, redeemed_at, last_used_at FROM planner.app_connection "
        "WHERE id = %s",
        (connection,),
    ).fetchone()
    return dict(zip(("refresh_hash", "previous_hash", "ended_at", "redeemed_at", "last_used_at"), found))


def _connected(conn: Any, owner: str, app: str = "Claude Code") -> tuple[str, str]:
    """A connection whose code was traded: its id and the hash of its refresh token."""
    connection, first = connections.make(conn, owner, app), _hash()
    assert connections.redeem(conn, connection, APP, first)
    return connection, first


def test_a_code_is_redeemed_once_and_a_second_try_ends_the_connection(conn):
    owner = _person()
    connection = connections.make(conn, owner, "Claude Code")
    assert connections.stands(conn, connection) is None, "nothing stands before its code is traded"

    assert connections.redeem(conn, connection, APP, _hash()).owner == owner
    assert connections.stands(conn, connection).owner == owner

    assert connections.redeem(conn, connection, APP, _hash()) is None
    assert connections.stands(conn, connection) is None, "a code used twice ends what the first use made"
    assert connections.redeem(conn, connection, APP, _hash()) is None, "and an ended one is never traded"


def test_a_code_is_refused_after_a_minute(conn):
    connection = connections.make(conn, _person(), "Claude Code")
    _move(conn, connection, created_at="61 seconds")
    assert connections.redeem(conn, connection, APP, _hash()) is None
    assert connections.stands(conn, connection) is None
    assert connections.redeem(conn, "no-such-connection", APP, _hash()) is None


def test_a_refresh_token_rotates_and_the_one_before_it_works_for_a_minute(conn):
    owner = _person()
    connection, first = _connected(conn, owner)
    second = _hash()

    assert connections.rotate(conn, connection, APP, first, second) == owner
    assert (_row(conn, connection)["refresh_hash"], _row(conn, connection)["previous_hash"]) == (second, first)

    # An app that lost the answer, or refreshed twice at once, sends the old token again and gets the same next one.
    assert connections.rotate(conn, connection, APP, first, second) == owner
    assert (_row(conn, connection)["refresh_hash"], _row(conn, connection)["previous_hash"]) == (second, first)
    # The old token names only its own successor.
    assert connections.rotate(conn, connection, APP, first, _hash()) is None
    assert _row(conn, connection)["refresh_hash"] == second and connections.stands(conn, connection).owner == owner

    third = _hash()
    assert connections.rotate(conn, connection, APP, second, third) == owner
    assert _row(conn, connection)["refresh_hash"] == third


def test_the_one_before_used_late_ends_the_connection(conn):
    owner = _person()
    connection, first = _connected(conn, owner)
    second = _hash()
    assert connections.rotate(conn, connection, APP, first, second) == owner
    _move(conn, connection, rotated_at="61 seconds")

    assert connections.rotate(conn, connection, APP, first, second) is None
    assert connections.stands(conn, connection) is None
    assert connections.rotate(conn, connection, APP, second, _hash()) is None, "the newest token ended with it"


def test_an_unknown_refresh_token_is_refused_and_ends_nothing(conn):
    owner = _person()
    connection, first = _connected(conn, owner)
    assert connections.rotate(conn, connection, APP, _hash(), _hash()) is None
    assert connections.rotate(conn, "no-such-connection", APP, first, _hash()) is None
    assert connections.stands(conn, connection).owner == owner
    assert _row(conn, connection)["refresh_hash"] == first


def test_a_refresh_token_works_only_for_the_client_that_traded_the_code(conn):
    owner = _person()
    connection, first = _connected(conn, owner)
    assert connections.rotate(conn, connection, "b" * 64, first, _hash()) is None
    assert connections.stands(conn, connection).owner == owner, "and nobody ends a connection by trying"
    assert connections.rotate(conn, connection, APP, first, _hash()) == owner


def test_a_connection_ends_after_30_days_unused(conn):
    owner = _person()
    connection, first = _connected(conn, owner)
    _move(conn, connection, redeemed_at="29 days")
    assert connections.stands(conn, connection).owner == owner
    used = _row(conn, connection)["last_used_at"]
    assert used is not None
    assert connections.stands(conn, connection).owner == owner
    assert _row(conn, connection)["last_used_at"] == used, "a use is recorded at most once a minute"

    _move(conn, connection, redeemed_at="2 days", last_used_at="31 days")
    assert connections.stands(conn, connection) is None
    assert connections.rotate(conn, connection, APP, first, _hash()) is None, "its refresh token ended with it"
    assert connections.of(conn, owner) == []


def test_the_eleventh_goal_in_a_day_is_refused_across_connections(conn):
    owner, other = _person(), _person("ben")
    first, _ = _connected(conn, owner)
    second, _ = _connected(conn, owner, "Claude")
    theirs, _ = _connected(conn, other)
    for _ in range(6):
        assert connections.take_goal(conn, first)
    places = [connections.take_goal(conn, second) for _ in range(4)]
    assert None not in places

    assert connections.take_goal(conn, first) is None
    assert connections.take_goal(conn, second) is None
    assert connections.take_goal(conn, theirs), "another person's goals are their own"

    # A goal the planner refused is given back, and frees its place. Asked twice, as a retry may, it frees only one.
    connections.give_back_goal(conn, second, places[0])
    connections.give_back_goal(conn, second, places[0])
    assert connections.take_goal(conn, first)
    assert connections.take_goal(conn, first) is None

    # Disconnecting an app does not start the count again.
    assert connections.end(conn, owner, second)
    third, _ = _connected(conn, owner)
    assert connections.take_goal(conn, third) is None

    # A place is free again a day after it was taken.
    conn.execute(
        "UPDATE planner.app_connection SET goals_made = ARRAY(SELECT made - interval '25 hours' "
        "FROM unnest(goals_made) AS made) WHERE id = %s",
        (second,),
    )
    assert connections.take_goal(conn, third)
    assert connections.take_goal(conn, "no-such-connection") is None


@pytest.mark.overlapping
def test_two_requests_at_once_do_not_both_take_the_tenth_goal(conn):
    owner = _person()
    first, _ = _connected(conn, owner)
    second, _ = _connected(conn, owner, "Claude")
    for _ in range(9):
        assert connections.take_goal(conn, first)
    start, taken = threading.Barrier(2), []

    def take(connection: str) -> None:
        with db.connect(autocommit=True) as own:
            start.wait(timeout=10)
            taken.append(connections.take_goal(own, connection) is not None)

    threads = [threading.Thread(target=take, args=(each,)) for each in (first, second)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert sorted(taken) == [False, True]


def test_a_person_sees_and_ends_only_their_own(http, conn):
    ana, ben = _person(), _person("ben")
    made = http.post("/v1/connections", json={"owner": ana.upper(), "app": "Claude Code"}, headers=SERVICE)
    assert made.status_code == 200, made.text
    hers = made.json()["id"]
    assert http.get("/v1/me/connections", headers=_as(ana)).json() == {"connections": []}, "its code is not traded yet"
    traded = http.post(
        f"/v1/connections/{hers}/redeem", json={"client_hash": APP, "refresh_hash": _hash()}, headers=SERVICE
    )
    assert traded.json() == {"redeemed": True}
    his, _ = _connected(conn, ben, "Claude")

    listed = http.get("/v1/me/connections", headers=_as(ana)).json()["connections"]
    assert [(each["id"], each["app"]) for each in listed] == [(hers, "Claude Code")]
    assert listed[0]["created_at"] and "refresh_hash" not in listed[0]
    assert http.post(f"/v1/connections/{hers}/stands", headers=SERVICE).json()["owner"] == ana

    assert http.delete(f"/v1/me/connections/{hers}", headers=_as(ben)).status_code == 404
    # An admin's role reads no more of another person's connections than a user's.
    assert http.delete(f"/v1/me/connections/{hers}", headers=_as(ben, "admin")).status_code == 404
    assert http.post(f"/v1/connections/{hers}/stands", headers=SERVICE).json()["owner"] == ana

    assert http.delete(f"/v1/me/connections/{hers}", headers=_as(ana)).status_code == 200
    assert http.get("/v1/me/connections", headers=_as(ana)).json() == {"connections": []}
    assert http.post(f"/v1/connections/{hers}/stands", headers=SERVICE).json() == {"owner": None, "app": None}
    assert http.delete(f"/v1/me/connections/{hers}", headers=_as(ana)).status_code == 404, "it ended already"
    assert connections.stands(conn, his).owner == ben


def test_the_service_routes_rotate_a_token_and_count_goals(http):
    ana = _person()
    connection = http.post("/v1/connections", json={"owner": ana, "app": "Claude"}, headers=SERVICE).json()["id"]
    first, second = _hash(), _hash()
    http.post(f"/v1/connections/{connection}/redeem", json={"client_hash": APP, "refresh_hash": first}, headers=SERVICE)

    rotated = http.post(
        f"/v1/connections/{connection}/rotate",
        json={"client_hash": APP, "old_hash": first, "new_hash": second},
        headers=SERVICE,
    )
    assert rotated.json() == {"owner": ana}
    refused = http.post(
        f"/v1/connections/{connection}/rotate",
        json={"client_hash": APP, "old_hash": _hash(), "new_hash": _hash()},
        headers=SERVICE,
    )
    assert refused.status_code == 200 and refused.json() == {"owner": None}

    goal = f"/v1/connections/{connection}/goal"
    places = [http.post(goal, headers=SERVICE).json()["place"] for _ in range(10)]
    assert all(places)
    assert http.post(goal, headers=SERVICE).json() == {"place": None}
    for _ in range(2):
        assert http.delete(goal, params={"place": places[3]}, headers=SERVICE).status_code == 200
    assert http.post(goal, headers=SERVICE).json()["place"]
    assert http.post(goal, headers=SERVICE).json() == {"place": None}, "one place came back, whoever asked twice"


def test_ending_a_persons_access_ends_their_connections(http, conn):
    pat = _person("pat")
    http.post("/v1/admin/users/seed", json={"users": [{"email": ROOT, "role": "admin"}]}, headers=SERVICE)
    assert http.post("/v1/admin/users", json={"email": pat}, headers=_as(ROOT, "admin")).status_code == 201
    connection, first = _connected(conn, pat)
    assert connections.stands(conn, connection).owner == pat

    assert http.delete(f"/v1/admin/users/{pat}", headers=_as(ROOT, "admin")).status_code == 200
    assert connections.stands(conn, connection) is None

    # Invited again, they connect their apps again: what they had does not come back.
    assert http.post("/v1/admin/users", json={"email": pat}, headers=_as(ROOT, "admin")).status_code == 201
    assert connections.stands(conn, connection) is None
    assert connections.rotate(conn, connection, APP, first, _hash()) is None


@pytest.mark.parametrize("role", ["user", "muxxy_dev", "admin"])
def test_a_console_user_cannot_call_the_service_routes(http, conn, role):
    ana = _person()
    connection, first = _connected(conn, ana)
    calls = [
        ("POST", "/v1/connections", {"owner": ana, "app": "Claude"}),
        ("POST", f"/v1/connections/{connection}/redeem", {"client_hash": APP, "refresh_hash": _hash()}),
        ("POST", f"/v1/connections/{connection}/rotate", {"client_hash": APP, "old_hash": first, "new_hash": _hash()}),
        ("POST", f"/v1/connections/{connection}/stands", None),
        ("POST", f"/v1/connections/{connection}/goal", None),
        ("DELETE", f"/v1/connections/{connection}/goal?place=2026-12-29T10:00:00Z", None),
    ]
    for method, path, body in calls:
        refused = http.request(method, path, json=body, headers=_as(ana, role))
        assert refused.status_code == 403, (method, path, refused.text)
    assert connections.stands(conn, connection).owner == ana
    assert _row(conn, connection)["refresh_hash"] == first


def test_an_app_that_connects_and_one_its_person_disconnects_is_recorded_as_theirs(http):
    """Connected is when the app trades its code, not Allow, which gives it nothing. Settings says that an app is not used
    yet, so its first use is recorded, and no later one. A refused trade, and a second Disconnect, record nothing."""
    ana, recorded = _person(), http.app.state.events.stored
    made = http.post("/v1/connections", json={"owner": ana, "app": "Claude Code"}, headers=SERVICE).json()["id"]
    assert not recorded, "nothing is connected yet"

    trade = {"client_hash": APP, "refresh_hash": _hash()}
    assert http.post(f"/v1/connections/{made}/redeem", json=trade, headers=SERVICE).json() == {"redeemed": True}
    for _ in range(2):
        stands = http.post(f"/v1/connections/{made}/stands", headers=SERVICE).json()
        assert stands == {"owner": ana, "app": "Claude Code"}
    assert http.delete(f"/v1/me/connections/{made}", headers=_as(_person("ben"))).status_code == 404
    assert http.delete(f"/v1/me/connections/{made}", headers=_as(ana)).status_code == 200
    assert http.delete(f"/v1/me/connections/{made}", headers=_as(ana)).status_code == 404
    assert http.post(f"/v1/connections/{made}/redeem", json=trade, headers=SERVICE).json() == {"redeemed": False}

    said = {"app": "Claude Code", "connection": made}
    assert [(each["event_type"], each["actor"], each["payload"]) for each in recorded.values()] == [
        ("app_connected", ana, said),
        ("app_first_used", ana, said),
        ("app_disconnected", ana, said),
    ]
