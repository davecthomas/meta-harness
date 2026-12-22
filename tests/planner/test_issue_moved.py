# Created by Muxxy in run t-d05284099051:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""A goal that takes an ended goal's issue leaves a record on the old goal (planner.issue_moved)."""

import uuid
from pathlib import Path

import pytest
from psycopg.types.json import Jsonb

from meta_harness import db
from meta_harness.planner import store

from .test_goal_save import OPERATOR
from .test_goal_save import served as base_served  # noqa: F401
from .test_planner import Events, FakeTasks, _no_title, migrated, registry  # noqa: F401
from .test_planning import REPO, _feature

MIGRATION = Path(store.__file__).parent / "migrations" / "0136_issue_moved.sql"


def _goal(conn) -> str:
    new = store.NewGoal(statement="Work.", repos=[REPO], label=f"mh:{uuid.uuid4().hex}")
    return store.create(conn, "ana", new)["id"]


def _ref() -> str:
    return f"{REPO}#{uuid.uuid4().int % 900000 + 100000}"


def _ended(conn, goal_id: str, status: str = "canceled") -> None:
    conn.execute("UPDATE planner.goal SET status = %s WHERE id = %s", (status, goal_id))


def _held(conn, goal_id: str, ref: str, title: str = "An issue") -> None:
    store.save_link(conn, ref, goal_id, REPO, "open", [], title=title)


def _moved(conn, goal_id: str) -> list[dict]:
    return store.moved_from(conn, goal_id)


@pytest.mark.db
def test_add_refs_records_the_goal_that_lost_a_dropped_issue(conn, real_plans) -> None:
    old, new, ref = _goal(conn), _goal(conn), _ref()
    _held(conn, old, ref)
    conn.execute("UPDATE planner.issue_link SET dropped = true WHERE ref = %s", (ref,))

    store.add_refs(conn, new, [(ref, REPO)])

    [row] = _moved(conn, old)
    assert row["ref"] == ref and row["title"] == "An issue" and row["holder"]["id"] == new


@pytest.mark.db
def test_add_refs_records_the_goal_that_lost_an_issue_by_ending(conn, real_plans) -> None:
    old, new, ref = _goal(conn), _goal(conn), _ref()
    _held(conn, old, ref)
    _ended(conn, old)

    store.add_refs(conn, new, [(ref, REPO)])

    assert [row["ref"] for row in _moved(conn, old)] == [ref]


@pytest.mark.db
def test_a_plan_taking_the_issue_records_the_move(conn, real_plans) -> None:
    old, new, ref = _goal(conn), _goal(conn), _ref()
    _held(conn, old, ref)
    _ended(conn, old, "met")

    with conn.cursor() as cur:
        store._plan_row(cur, new, ref, REPO)

    [row] = _moved(conn, old)
    assert row["holder"]["id"] == new


@pytest.mark.db
def test_release_from_an_ended_goal_records_the_move_and_leaves_an_open_goal_alone(conn, real_plans) -> None:
    ended, open_goal, gone, kept = _goal(conn), _goal(conn), _ref(), _ref()
    _held(conn, ended, gone)
    _held(conn, open_goal, kept)
    _ended(conn, ended)

    assert store.release_from_ended_goal(conn, gone)
    assert not store.release_from_ended_goal(conn, kept)

    [row] = _moved(conn, ended)
    assert row["ref"] == gone and row["holder"] is None
    assert _moved(conn, open_goal) == []


@pytest.mark.db
def test_forget_link_records_the_move_of_a_dropped_link(conn, real_plans) -> None:
    old, ref = _goal(conn), _ref()
    _held(conn, old, ref)
    conn.execute("UPDATE planner.issue_link SET dropped = true WHERE ref = %s", (ref,))

    store.forget_link(conn, ref)

    assert [row["ref"] for row in _moved(conn, old)] == [ref]


@pytest.mark.db
def test_a_second_move_updates_the_time_and_the_holder_is_read_each_time(conn, real_plans) -> None:
    first, second, third, ref = _goal(conn), _goal(conn), _goal(conn), _ref()
    _held(conn, first, ref)
    _ended(conn, first)
    store.add_refs(conn, second, [(ref, REPO)])
    [before] = conn.execute("SELECT moved_at FROM planner.issue_moved WHERE goal_id = %s", (first,)).fetchall()
    _ended(conn, second)
    store.add_refs(conn, third, [(ref, REPO)])

    [after] = conn.execute("SELECT moved_at FROM planner.issue_moved WHERE goal_id = %s", (first,)).fetchall()
    assert after[0] >= before[0]
    assert _moved(conn, first)[0]["holder"]["id"] == third
    assert _moved(conn, second)[0]["holder"]["id"] == third


@pytest.mark.db
def test_an_issue_moved_back_is_left_out(conn, real_plans) -> None:
    old, new, ref = _goal(conn), _goal(conn), _ref()
    _held(conn, old, ref)
    _ended(conn, old)
    store.add_refs(conn, new, [(ref, REPO)])
    _ended(conn, new)
    _ended(conn, old, "planning")

    store.add_refs(conn, old, [(ref, REPO)])

    assert _moved(conn, old) == []


@pytest.mark.db
def test_the_backfill_adds_a_row_from_an_issue_joined_event(conn, real_plans) -> None:
    old, new, ref, same = _goal(conn), _goal(conn), _ref(), _ref()
    _held(conn, new, ref, title="Now new's")
    _held(conn, new, same)
    conn.execute(
        "INSERT INTO events.event_type (name, schema_version, json_schema, retention_class) "
        "VALUES ('issue_joined', 1, '{}', 'long') ON CONFLICT DO NOTHING"
    )
    for goal, held in ((old, ref), (new, same)):
        conn.execute(
            "INSERT INTO events.event (event_id, event_type, schema_version, time_utc, source, payload) "
            "VALUES (%s, 'issue_joined', 1, now(), 'planner', %s)",
            (uuid.uuid4(), Jsonb({"ref": held, "goal_id": goal})),
        )

    conn.execute(MIGRATION.read_text())

    [row] = _moved(conn, old)
    assert row["ref"] == ref and row["title"] == "Now new's" and row["holder"]["id"] == new
    assert _moved(conn, new) == []


@pytest.mark.db
def test_a_canceled_goals_issue_taken_by_a_new_goal_shows_in_moved(base_served) -> None:  # noqa: F811
    client, _ = base_served
    old, new = _feature(client, label="old"), _feature(client, label="new")
    ref = _ref()
    with db.connect(autocommit=True) as conn:
        _held(conn, old["id"], ref, title="Shared")
        _ended(conn, old["id"])
        store.add_refs(conn, new["id"], [(ref, REPO)])

    answer = client.get(f"/v1/goals/{old['id']}/issues", headers=OPERATOR).json()

    [moved] = answer["moved"]
    assert moved["ref"] == ref and moved["title"] == "Shared" and moved["moved_at"]
    assert moved["holder"]["id"] == new["id"] and moved["holder"]["title"]
    assert client.get(f"/v1/goals/{new['id']}/issues", headers=OPERATOR).json()["moved"] == []
