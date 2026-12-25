# Created by the meta-harness in run t-3f17a3fdb474:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

# Created by the meta-harness in run t-ea11e28a2d3d:run-1.

"""The goal's watch and intake_at columns and the link's repo_reason."""

import uuid
from datetime import UTC, datetime

import pytest

from meta_harness import owners
from meta_harness.planner import store
import goal_rows

from .test_planner import migrated  # noqa: F401 - fixture


def _new(**more: object) -> store.NewGoal:
    return store.NewGoal(statement="Work.", repos=["o/r"], label=f"mh:{uuid.uuid4().hex}", **more)


def _watch(since: str, stopped_at: str | None = None) -> dict:
    return {"repos": [], "since": since, "stopped_at": stopped_at}


@pytest.mark.db
def test_a_goal_saved_without_watch_reads_none(conn, real_plans) -> None:
    goal = store.get(conn, store.create(conn, "ana", _new())["id"])
    assert goal["watch"] is None and goal["intake_at"] is None


@pytest.mark.db
def test_create_saves_watch_and_set_watch_changes_it(conn, real_plans) -> None:
    goal = store.create(conn, "ana", _new(watch=_watch("2030-01-01T00:00:00+00:00")))
    assert store.get(conn, goal["id"])["watch"] == _watch("2030-01-01T00:00:00+00:00")
    store.set_watch(conn, goal["id"], _watch("2030-02-01T00:00:00+00:00"))
    assert store.get(conn, goal["id"])["watch"]["since"] == "2030-02-01T00:00:00+00:00"
    store.set_watch(conn, goal["id"], None)
    assert store.get(conn, goal["id"])["watch"] is None


@pytest.mark.db
def test_set_intake_saves_and_clears_a_time(conn, real_plans) -> None:
    goal = store.create(conn, "ana", _new())
    at = datetime(2030, 1, 1, tzinfo=UTC)
    store.set_intake(conn, goal["id"], at)
    assert datetime.fromisoformat(store.get(conn, goal["id"])["intake_at"]) == at
    store.set_intake(conn, goal["id"], None)
    assert store.get(conn, goal["id"])["intake_at"] is None


@pytest.mark.db
def test_watching_goals_skips_stopped_watches_and_orders_by_since(conn, real_plans) -> None:
    late = store.create(conn, "ana", _new(watch=_watch("2031-03-01T00:00:00+00:00")))
    early = store.create(conn, "ana", _new(watch=_watch("2031-01-01T00:00:00+00:00")))
    stopped = store.create(conn, "ana", _new(watch=_watch("2031-02-01T00:00:00+00:00", "2031-02-02T00:00:00+00:00")))
    plain = store.create(conn, "ana", _new())
    ids = [g["id"] for g in store.watching_goals(conn)]
    assert stopped["id"] not in ids and plain["id"] not in ids
    assert ids.index(early["id"]) < ids.index(late["id"])


@pytest.mark.db
def test_a_link_saves_its_repo_reason(conn, real_plans) -> None:
    goal = store.create(conn, "ana", _new())
    ref = f"o/r#{uuid.uuid4().int % 100000}"
    store.save_link(conn, ref, goal["id"], "o/r", "planned", [])
    assert store.link(conn, ref)["repo_reason"] is None
    store.set_link_repo_reason(conn, ref, "the title names it")
    assert store.link(conn, ref)["repo_reason"] == "the title names it"


@pytest.mark.db
def test_a_reopened_issue_stays_held_for_its_repo_and_loses_any_other_hold(conn, real_plans) -> None:
    """A hold for the issue's repo (no_repo) keeps the goal's first repo as a stand-in: a reopen gives the issue no
    repo, so the hold stays, and the stand-in is never taken for the issue's own. Any other hold goes, since a plan
    decides on the issue again."""
    goal = store.create(conn, "ana", _new())
    by_repo, by_size = f"jira:R-{uuid.uuid4().hex[:8]}", f"jira:S-{uuid.uuid4().hex[:8]}"
    for ref, kind in ((by_repo, store.NO_REPO), (by_size, "size")):
        store.save_link(conn, ref, goal["id"], "o/r", "closed", [])
        store.set_link_held(conn, ref, f"held as {kind}", kind)

    assert store.reopen_link(conn, goal["id"], by_repo) and store.reopen_link(conn, goal["id"], by_size)

    kept, cleared = store.link(conn, by_repo), store.link(conn, by_size)
    assert (kept["state"], kept["held_kind"], kept["held_reason"]) == ("open", store.NO_REPO, "held as no_repo")
    assert (cleared["state"], cleared["held_kind"], cleared["held_reason"]) == ("open", None, None)
    assert store.place_link(conn, goal["id"], by_repo, "o/s", None), "a real repo lifts it"
    placed = store.link(conn, by_repo)
    assert (placed["repo"], placed["held_kind"], placed["held_reason"]) == ("o/s", None, None)


@pytest.mark.db
def test_a_goal_created_started_in_review_has_its_started_at_set(conn, real_plans) -> None:
    started = store.create(conn, "ana", _new(start=True, goal_type="spec", stops_after="review", stage="review"))
    saved = store.create(conn, "ana", _new(start=False))
    assert (started["status"], started["started_at"] is not None) == ("reviewing", True)
    assert saved["started_at"] is None


@pytest.mark.db
def test_repos_of_own_leaves_out_another_persons_goal_and_a_sysadmin_goal(conn, real_plans) -> None:
    own = goal_rows.insert(conn, "ana", repos=["o/r", "o/s"])
    old = goal_rows.insert(conn, "Ana", repos=["o/r"], owner=None)
    others = [goal_rows.insert(conn, "bo"), goal_rows.insert(conn, "ana", audience=owners.SYSADMIN)]
    not_asked = goal_rows.insert(conn, "ana")
    found = store.repos_of_own(conn, [own, old, *others], "ana")
    assert found == {own: ["o/r", "o/s"], old: ["o/r"]} and not_asked not in found
