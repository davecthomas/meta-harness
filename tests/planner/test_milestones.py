"""A person's first merged pull request and first goal met are each due once, until the console marks them shown
(planner/milestones.py, planner/notices.py, docs/technical-design.md, "Milestones and notices")."""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient

from meta_harness import db
from meta_harness.events import store as event_store
from meta_harness.events.client import new_event
from meta_harness.planner import milestones, notices
from meta_harness.planner.service import create_app
import goal_rows

from .test_planner import Events, FakeTasks, FakeTracker, _no_title, migrated  # noqa: F401

pytestmark = pytest.mark.db

MIGRATION = Path(milestones.__file__).with_name("migrations") / "0125_user_notice.sql"
PR = "https://github.com/davecthomas/meta-harness/pull/7"


def _as(who: str, role: str = "user") -> dict[str, str]:
    return {"Authorization": "Bearer svc", "X-MH-Actor": who, "X-MH-Role": role}


def _person(name: str) -> str:
    return f"{name}-{uuid.uuid4().hex[:6]}@example.com"


World = tuple[TestClient, Events, FakeTasks]


@pytest.fixture
def world(migrated: Any) -> Iterator[World]:  # noqa: F811
    # The pass reads the test's own events, which start at position 1.
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.milestone_read SET position = 0")
    milestones.forget()
    events, tasks = Events(), FakeTasks()
    app = create_app(
        events, cast(Any, FakeTracker()), cast(Any, tasks), operator_keys={}, service_keys={"svc": "console"},
        sweep_seconds=0, titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as http:
        yield http, events, tasks


def _goal(owner: str, **columns: Any) -> str:
    with db.connect(autocommit=True) as conn:
        return goal_rows.insert(conn, owner, **columns)


def _task(tasks: FakeTasks, goal_id: str | None, title: str = "Add the CSV export") -> str:
    return tasks.create(external_ref=f"ref-{uuid.uuid4().hex[:8]}", goal_id=goal_id, title=title)["id"]


def _merged(events: Events, task_id: str, url: str = PR) -> None:
    merged = {"pr_url": url, "head_sha": "abc"}
    events.emit("pull_request_merged", merged, task_id=task_id, time_utc=datetime.now(UTC).isoformat())


def _met(events: Events, goal_id: str) -> None:
    events.emit("goal_met", {"goal_id": goal_id, "reason": "done"}, tags={"goal_id": goal_id})


def _due(http: TestClient, who: str) -> list[dict[str, Any]]:
    answered = http.get("/v1/me/notices", headers=_as(who))
    assert answered.status_code == 200, answered.text
    return answered.json()["notices"]


def _shown(http: TestClient, who: str, key: str) -> list[dict[str, Any]]:
    answered = http.post("/v1/me/notices/seen", json={"key": key}, headers=_as(who))
    assert answered.status_code == 200, answered.text
    return answered.json()["notices"]


def test_a_first_merged_pull_request_is_due_until_a_send_marks_it_shown(world: World) -> None:
    http, events, tasks = world
    ana = _person("ana")
    task = _task(tasks, _goal(ana))
    _merged(events, task)

    assert milestones.turn(events, tasks) == 1
    [due] = _due(http, ana)
    assert {k: due[k] for k in ("key", "kind", "says", "label", "link", "celebrate")} == {
        "key": notices.FIRST_MERGE,
        "kind": notices.FIRST_MERGE,
        "says": notices.KINDS[notices.FIRST_MERGE].says,
        "label": "Add the CSV export",
        "link": PR,
        "celebrate": True,
    }
    # Her console is told, by an event that names her as its owner and so reaches her alone (owners.event_clause).
    assert ("user_notice_due", {"owner": ana, "kind": notices.FIRST_MERGE, "key": notices.FIRST_MERGE}) in events.events
    assert _due(http, _person("bo")) == [], "another person has no milestone of hers"

    assert _shown(http, ana, notices.FIRST_MERGE) == []
    assert _due(http, ana) == []
    # A later merge is no first one: nothing more is due.
    _merged(events, _task(tasks, _goal(ana)), url=PR.replace("/7", "/8"))
    assert milestones.turn(events, tasks) == 0
    assert _due(http, ana) == []


def test_a_first_goal_met_is_due_until_a_send_marks_it_shown(world: World) -> None:
    http, events, tasks = world
    ana = _person("ana")
    goal = _goal(ana, title="CSV export")
    _met(events, goal)

    assert milestones.turn(events, tasks) == 1
    [due] = _due(http, ana)
    assert (due["key"], due["label"], due["link"], due["celebrate"]) == (
        notices.FIRST_GOAL_MET,
        "CSV export",
        f"/goals/{goal}",
        True,
    )
    assert _shown(http, ana, notices.FIRST_GOAL_MET) == []
    assert _due(http, ana) == []
    _met(events, _goal(ana))
    assert milestones.turn(events, tasks) == 0


def test_both_milestones_are_due_together_oldest_first_and_each_is_marked_alone(world: World) -> None:
    http, events, tasks = world
    ana = _person("ana")
    goal = _goal(ana)
    _merged(events, _task(tasks, goal))
    _met(events, goal)
    assert milestones.turn(events, tasks) == 2
    assert [n["key"] for n in _due(http, ana)] == [notices.FIRST_MERGE, notices.FIRST_GOAL_MET]
    assert [n["key"] for n in _shown(http, ana, notices.FIRST_MERGE)] == [notices.FIRST_GOAL_MET]
    # A send that comes twice, or names a notice that is not theirs, changes nothing.
    assert [n["key"] for n in _shown(http, ana, notices.FIRST_MERGE)] == [notices.FIRST_GOAL_MET]
    assert [n["key"] for n in _shown(http, _person("bo"), notices.FIRST_GOAL_MET)] == []
    assert [n["key"] for n in _due(http, ana)] == [notices.FIRST_GOAL_MET]


def test_a_sysadmin_goal_and_a_merge_of_no_goal_are_nobodys_milestones(world: World) -> None:
    http, events, tasks = world
    _met(events, _goal("system", audience="sysadmin", label=None))
    _merged(events, _task(tasks, None))
    _merged(events, "t-gone")
    assert milestones.turn(events, tasks) == 0


def test_the_pass_reads_each_event_once_and_goes_on_from_the_newest(world: World) -> None:
    http, events, tasks = world
    ana = _person("ana")
    task = _task(tasks, _goal(ana))
    _merged(events, task)
    asked: list[str] = []
    first = tasks.get

    def counted(task_id: str) -> dict[str, Any]:
        asked.append(task_id)
        return first(task_id)

    tasks.get = counted  # type: ignore[method-assign]
    # The event service says how far the log goes, past the merge: the pass goes on from there.
    read = events.read
    events.read = lambda *args, **kwargs: {**read(*args, **kwargs), "latest_position": 40}  # type: ignore[method-assign]
    milestones.turn(events, tasks)
    milestones.turn(events, tasks)
    assert asked == [task], "the second turn reads the merge again and passes over it"
    with db.connect(autocommit=True) as conn:
        assert conn.execute("SELECT position FROM planner.milestone_read").fetchone() == (40,)


def _stored(event: dict[str, Any]) -> event_store.NewEvent:
    """An event as the event service stores it."""
    return event_store.NewEvent(
        **{**event, "event_id": uuid.UUID(event["event_id"]), "time_utc": datetime.fromisoformat(event["time_utc"])}
    )


def test_a_milestone_reached_before_the_release_is_kept_as_seen_and_the_pass_starts_after_it(migrated: Any) -> None:  # noqa: F811
    """The migration that made the notices keeps each person's milestones so far as seen, so nobody is celebrated
    for a first merge from before it."""
    ana, bo = _person("ana"), _person("bo")
    met_goal, merged_goal = _goal(ana), _goal(bo)
    task = f"t-{uuid.uuid4().hex[:12]}"
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO tasks.task (id, caller, external_ref, repo, task_type, goal_id, priority, title, "
            "description, acceptance_checks, status) VALUES (%s, 'planner', %s, 'davecthomas/meta-harness', 'bug', "
            "%s, 0, 'A task', 'Do it.', '[]', 'closed')",
            (task, f"ref-{uuid.uuid4().hex[:8]}", merged_goal),
        )
        event_store.sync_registry(conn)
        event_store.append(
            conn,
            [
                _stored(new_event("goal_met", "test", {"goal_id": met_goal}, tags={"goal_id": met_goal})),
                _stored(new_event("pull_request_merged", "test", {"pr_url": PR, "head_sha": "abc"}, task_id=task)),
            ],
        )
        newest = conn.execute("SELECT max(position) FROM events.event").fetchone()[0]
        conn.execute("DELETE FROM planner.milestone_read")
        conn.execute(MIGRATION.read_text())
        assert conn.execute("SELECT position FROM planner.milestone_read").fetchone() == (newest,)
        kept = conn.execute(
            "SELECT owner, key, seen_at IS NOT NULL FROM planner.user_notice WHERE owner = ANY(%s) ORDER BY owner",
            ([ana, bo],),
        ).fetchall()
    assert kept == [(ana, notices.FIRST_GOAL_MET, True), (bo, notices.FIRST_MERGE, True)]
