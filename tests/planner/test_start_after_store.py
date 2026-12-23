# Created by the meta-harness in run t-b5a258203489:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""A goal's start_after and start_after_refs columns: what create writes, what a read returns, what update clears."""

import uuid

import pytest

from meta_harness import db, migrations
from meta_harness.planner import store


def _new(**more: object) -> store.NewGoal:
    return store.NewGoal(statement="Work.", repos=["o/r"], label=f"mh:{uuid.uuid4().hex}", **more)


@pytest.mark.db
def test_a_goal_with_start_after_is_paused_and_never_started(conn, real_plans) -> None:
    goal = store.create(conn, "ana", _new(start_after=["g-aaaaaaaaaaaa", "g-bbbbbbbbbbbb"]))
    assert goal["status"] == "paused" and goal["started_at"] is None
    assert store.get(conn, goal["id"])["start_after"] == ["g-aaaaaaaaaaaa", "g-bbbbbbbbbbbb"]


@pytest.mark.db
def test_a_goal_with_start_after_refs_reads_back_its_pairs(conn, real_plans) -> None:
    goal = store.create(conn, "ana", _new(start_after_refs=[("o/r#1", "o/r"), ("o/r#2", "o/r")]))
    assert store.get(conn, goal["id"])["start_after_refs"] == [("o/r#1", "o/r"), ("o/r#2", "o/r")]


@pytest.mark.db
def test_a_goal_made_without_either_reads_empty_lists(conn, real_plans) -> None:
    goal = store.create(conn, "ana", _new())
    assert goal["status"] == "planning"
    assert goal["start_after"] == [] and goal["start_after_refs"] == []


@pytest.mark.db
def test_update_clears_both(conn, real_plans) -> None:
    goal = store.create(conn, "ana", _new(start_after=["g-aaaaaaaaaaaa"], start_after_refs=[("o/r#1", "o/r")]))
    cleared, changed = store.update(conn, goal["id"], start_after=None, start_after_refs=None)
    assert cleared["start_after"] == [] and cleared["start_after_refs"] == []
    assert set(changed) == {"start_after", "start_after_refs"}
    assert changed == {"start_after": ["g-aaaaaaaaaaaa"], "start_after_refs": [("o/r#1", "o/r")]}


@pytest.mark.db
def test_clearing_lists_a_goal_never_had_changes_nothing(conn, real_plans) -> None:
    goal = store.create(conn, "ana", _new())
    assert (goal["status"], goal["start_after"], goal["start_after_refs"]) == ("planning", [], [])
    for cleared in (None, []):
        _, changed = store.update(conn, goal["id"], start_after=cleared, start_after_refs=cleared)
        assert changed == {}


@pytest.mark.db
def test_setting_the_pairs_a_goal_already_holds_changes_nothing(conn, real_plans) -> None:
    pairs = [("o/r#1", "o/r"), ("o/r#2", "o/r")]
    goal = store.create(conn, "ana", _new(start_after=["g-aaaaaaaaaaaa"], start_after_refs=pairs))
    assert store.get(conn, goal["id"])["start_after_refs"] == pairs
    _, changed = store.update(conn, goal["id"], start_after=["g-aaaaaaaaaaaa"], start_after_refs=list(pairs))
    assert changed == {}
    _, changed = store.update(conn, goal["id"], start_after_refs=[["o/r#1", "o/r"], ["o/r#2", "o/r"]])
    assert changed == {}


@pytest.mark.db
def test_create_refuses_duplicates(conn, real_plans) -> None:
    with pytest.raises(store.Invalid, match="more than once"):
        store.create(conn, "ana", _new(start_after=["g-aaaaaaaaaaaa", "g-aaaaaaaaaaaa"]))


def test_create_refuses_its_own_id(monkeypatch) -> None:
    monkeypatch.setattr(store, "new_goal_id", lambda: "g-selfselfself")
    with pytest.raises(store.Invalid, match="after itself"):
        store.create(None, "ana", _new(start_after=["g-selfselfself"]))  # type: ignore[arg-type]


@pytest.fixture
def conn():
    """The planner's database, migrated; the test skips without Postgres."""
    try:
        with db.connect() as migrating:
            migrations.apply(migrating)
    except Exception as err:  # noqa: BLE001
        pytest.skip(f"no Postgres at {db.database_url()}: {err}")
    with db.connect(autocommit=True) as conn:
        yield conn
