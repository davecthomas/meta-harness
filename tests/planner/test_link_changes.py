"""A hold, a lift and a reopen of an issue each send their event, once, after the write is saved
(planner/link_changes.py)."""

from collections.abc import Callable

import psycopg
import pytest

import goal_rows
from meta_harness import db
from meta_harness.planner import link_changes, plan_holds, store

from . import test_label_watch
from .test_label_watch import _made, _turn, api, app  # noqa: F401
from .test_planner import OPERATOR, REPO, Events, _label, _number, migrated, registry  # noqa: F401

pytestmark = pytest.mark.db
parts = test_label_watch.parts

Changes = list[link_changes.Change]
HELD_EVENTS = ("issue_held", "issue_released", "issue_reopened")


@pytest.fixture
def goal(conn: psycopg.Connection) -> str:
    return goal_rows.insert(conn, "dave", repos=[REPO], label=None)


def _added(conn: psycopg.Connection, goal_id: str) -> str:
    ref = f"github:{REPO}#{_number()}"
    store.add_refs(conn, goal_id, [(ref, REPO)])
    return ref


def _sent(conn: psycopg.Connection, write: Callable[[Changes], object]) -> list[tuple[str, dict]]:
    """The events of one write, with the goal and the issue every one of them names left out."""
    events, changed = Events(), []
    write(changed)
    link_changes.record(events, changed, "dave")
    assert all(each["actor"] == "dave" for each in events.stored.values())
    assert all(each["tags"] == {"goal_id": each["payload"]["goal_id"]} for each in events.stored.values())
    return [(name, {k: v for k, v in said.items() if k not in ("ref", "goal_id")}) for name, said in events.events]


def test_a_hold_is_said_once_and_again_when_another_thing_holds_the_issue(conn, goal):
    ref = _added(conn, goal)
    assert _sent(conn, lambda changed: store.set_link_held(conn, ref, "Too large", "size", changed=changed)) == [
        ("issue_held", {"held_kind": "size"})
    ]
    assert _sent(conn, lambda changed: store.set_link_held(conn, ref, "Too large", "size", changed=changed)) == []
    assert _sent(conn, lambda changed: store.set_link_held(conn, ref, "Says no paths", "gaps", changed=changed)) == [
        ("issue_held", {"held_kind": "gaps"})
    ]


def test_a_plans_hold_says_its_cause_and_no_later_hold_repeats_it(conn, goal):
    ref = _added(conn, goal)
    why = {ref: "Muxxy could not plan this issue: x"}
    held = _sent(conn, lambda changed: plan_holds.hold(conn, goal, why, {ref: "cause-1"}, changed))
    assert held == [("issue_held", {"held_kind": plan_holds.HOLD, "held_cause": "cause-1"})]
    held = _sent(conn, lambda changed: plan_holds.hold(conn, goal, why, {ref: "cause-2"}, changed))
    assert held == [("issue_held", {"held_kind": plan_holds.HOLD, "held_cause": "cause-2"})]
    # The column keeps the last plan's cause, which is not why the issue is held now.
    held = _sent(conn, lambda changed: store.set_link_held(conn, ref, "Joined", "after_plan", changed=changed))
    assert held == [("issue_held", {"held_kind": "after_plan"})]


@pytest.mark.parametrize(
    "lift",
    [
        lambda conn, goal_id, ref, changed: store.set_link_held(conn, ref, None, changed=changed),
        lambda conn, goal_id, ref, changed: store.release_for_task(conn, ref, goal_id, changed=changed),
        lambda conn, goal_id, ref, changed: store.plan_keep(conn, goal_id, ref, REPO, [], changed=changed),
    ],
)
def test_a_lift_is_said_once_with_why_the_issue_was_held(conn, goal, lift):
    ref = _added(conn, goal)
    store.set_link_held(conn, ref, "Too large", "size")
    assert _sent(conn, lambda changed: lift(conn, goal, ref, changed)) == [
        ("issue_released", {"held_reason": "Too large"})
    ]
    assert _sent(conn, lambda changed: lift(conn, goal, ref, changed)) == []


def test_a_reopened_and_a_closed_issue_are_said_once(conn, goal):
    ref = _added(conn, goal)
    assert _sent(conn, lambda changed: store.set_link_state(conn, ref, "closed", changed)) == [("issue_closed", {})]
    assert _sent(conn, lambda changed: store.reopen_link(conn, goal, ref, changed)) == [("issue_reopened", {})]
    assert _sent(conn, lambda changed: store.reopen_link(conn, goal, ref, changed)) == []


def test_an_issue_a_goal_takes_is_added_whatever_goal_or_hold_it_had(conn, goal):
    ref = f"github:{REPO}#{_number()}"
    pair = [(ref, REPO)]
    assert _sent(conn, lambda changed: store.add_refs(conn, goal, pair, changed=changed)) == [("issue_added", {})]
    assert _sent(conn, lambda changed: store.add_refs(conn, goal, pair, changed=changed)) == []
    store.mark_removed(conn, goal, [ref])
    assert _sent(conn, lambda changed: store.add_refs(conn, goal, pair, changed=changed)) == [("issue_added", {})]


def test_a_write_that_fails_says_nothing(conn, goal):
    ref, changed = _added(conn, goal), []
    with pytest.raises(RuntimeError), conn.transaction(), link_changes.noting(conn, ref, changed):
        conn.execute("UPDATE planner.issue_link SET held_kind = 'size' WHERE ref = %s", (ref,))
        raise RuntimeError
    assert changed == []


def test_the_sweeps_hold_lift_and_reopen_are_each_said_once_after_they_are_saved(api, app, parts, monkeypatch):  # noqa: F811
    events, tracker, tasks = parts
    label = _label()
    made = _made(api, label, repos=[REPO])
    ref = tracker.add(REPO, _number(), labels=[label])
    read: list[tuple[str, str, str | None]] = []
    emit = events.emit

    def emitted(event_type: str, payload: dict | None = None, **fields: object) -> str:
        if event_type in HELD_EVENTS and (payload or {}).get("ref") == ref:
            # Another connection, as whoever hears the event has: it sees only what is saved.
            with db.session(autocommit=True) as other:
                link = store.link(other, ref) or {}
            read.append((event_type, link["state"], link["held_kind"]))
        return emit(event_type, payload, **fields)

    monkeypatch.setattr(events, "emit", emitted)
    planned = [True]
    monkeypatch.setattr(store, "plan_covers", lambda conn, goal_id, ref, seen=frozenset(): planned[0])

    def sweep() -> None:
        swept = api.post(f"/v1/goals/{made['id']}/sweep", headers=OPERATOR)
        assert swept.json()["errors"] == [], swept.text

    _turn(app)
    tracker.issues[ref].state = "closed"
    [task] = [task for task in tasks.tasks.values() if task["external_ref"] == ref]
    task["status"] = "closed"
    sweep()
    assert read == []

    tracker.issues[ref].state = "open"
    planned[0] = False
    _turn(app)
    sweep()
    assert read == [("issue_reopened", "open", None), ("issue_held", "open", "after_plan")]

    planned[0] = True
    sweep()
    sweep()
    assert read[2:] == [("issue_released", "open", None)]
