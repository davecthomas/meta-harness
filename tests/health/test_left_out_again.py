# Created by the meta-harness in run t-ae79794d908d:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

# ruff: noqa: F811 - the conn fixture is imported from test_store
"""A problem logged again after a plan of the Self-healing system goal left its issue out is checked again, once for
each leave-out (health/filing.back_from_left_out). A bug has its issue written again and taken back into the goal;
any other answer leaves it out. The model and the tracker are fakes."""

import asyncio
from datetime import timedelta

import pytest

from meta_harness import work
from meta_harness.health import assess, filing, rules, store
from meta_harness.health.settings import LABEL
from meta_harness.planner import membership
from meta_harness.planner import store as planner_store

from .test_filing import REASON, Emitted, Model, Tracker, _file, _row, _seed, named_work, offline  # noqa: F401
from .test_store import NOW, conn, migrated  # noqa: F401
from .test_verifying import REPO

pytestmark = pytest.mark.db

WHY = "The fallback works as meant, so the plan left this issue out."
LEFT = NOW + timedelta(hours=2)
LOGGED = NOW + timedelta(hours=3)
LATER = NOW + timedelta(hours=4)


def _forget_the_issues(conn) -> None:
    """No goal holds the issues this module files: the goals end and their links go."""
    held = "SELECT goal_id FROM planner.issue_link WHERE ref LIKE 'jira:VL-%'"
    conn.execute(f"UPDATE planner.goal SET status = 'canceled' WHERE id IN ({held})")
    conn.execute("DELETE FROM planner.issue_link WHERE ref LIKE 'jira:VL-%'")


@pytest.fixture(autouse=True)
def issues_held_by_no_goal(conn):
    _forget_the_issues(conn)
    yield
    _forget_the_issues(conn)


def _left_out(conn, tracker: Tracker) -> tuple[str, str]:
    """A high defect filed as a bug, whose issue the plan of an open goal then left out for WHY, and which was
    logged again after that. Returns the goal's id and the issue's ref."""
    _seed(conn)
    ref = _file(tracker, Emitted(), Model())["ref"]
    goal = planner_store.create(
        conn,
        "root@example.com",
        planner_store.NewGoal(
            statement="Fix what System health files", repos=[REPO], label=LABEL, watch={"repos": [REPO]}
        ),
    )
    goal_id = str(goal["id"])
    conn.execute("UPDATE planner.goal SET status = 'active', plan_approved_at = now() WHERE id = %s", (goal_id,))
    planner_store.add_refs(conn, goal_id, [(ref, REPO)], picked=False)
    planner_store.drop_ref(conn, goal_id, ref)
    assert store.plan_left_out(conn, ref, goal_id, WHY, LEFT)
    conn.execute("UPDATE planner.health_problem SET last_seen = %s WHERE signature = 'sig-loud'", (LOGGED,))
    return goal_id, ref


def _again(tracker: Tracker, events: Emitted, model: Model, now=LATER) -> list[str]:
    with work.Work.for_deployment("Muxxy Health").run():
        return asyncio.run(filing.back_from_left_out(tracker, events, model.transport(), now))


def _removed(goal_id: str) -> list[str]:
    with work.Work.for_deployment("Muxxy Health").run():
        return [link["ref"] for link in membership.removed(goal_id)]


def test_a_problem_logged_again_after_the_leave_out_gets_one_new_check_that_reads_the_plans_reason(conn) -> None:
    tracker = Tracker()
    _left_out(conn, tracker)
    model = Model(verdict=rules.UNSURE)

    assert _again(tracker, Emitted(), model) == []
    assert _again(tracker, Emitted(), model, LATER + timedelta(hours=1)) == []

    assert len(model.asked) == 1, "one check for the leave-out, and none for the same leave-out again"
    assert WHY in model.asked[0]["prompt"]
    kept = assess.Check.of(_row(conn)["assessment"])
    assert kept is not None and kept.verdict == rules.UNSURE and kept.at == LATER.isoformat()
    assert tracker.rewritten == []


def test_a_bug_writes_the_issue_again_and_the_goal_holds_it_again(conn) -> None:
    tracker = Tracker()
    goal_id, ref = _left_out(conn, tracker)
    assert _removed(goal_id) == [ref]
    events = Emitted()

    assert _again(tracker, events, Model()) == ["sig-loud"]

    [(rewritten, title, body)] = tracker.rewritten
    assert rewritten == ref and title == "The update cap logs an error on every sweep"
    assert "## Problem" in body and "A goal at its update cap logs an error each sweep." in body
    assert _removed(goal_id) == []
    link = planner_store.link(conn, ref)
    assert link is not None and link["goal_id"] == goal_id and not link.get("dropped")
    assert ("issue_added", {"ref": ref, "goal_id": goal_id}) in events.emitted
    assert any(p[0] == "sig-loud" and "left its issue out" in p[3] for p in events.moves())
    assert tracker.issues[ref].labels == [LABEL]
    # Taken back: a pass after it checks and writes nothing more.
    model = Model()
    assert _again(tracker, Emitted(), model, LATER + timedelta(hours=1)) == []
    assert model.asked == [] and len(tracker.rewritten) == 1


def test_no_fault_keeps_the_issue_out_and_the_card_gives_the_checks_reason(conn) -> None:
    tracker = Tracker()
    goal_id, ref = _left_out(conn, tracker)

    assert _again(tracker, Emitted(), Model(verdict=rules.NOT_A_BUG)) == []

    assert _removed(goal_id) == [ref] and tracker.rewritten == []
    card = store.one(conn, "sig-loud", LATER)
    assert REASON in store.next_step(card)
    assert card["left_out"]["reason"] == WHY


def test_a_problem_not_logged_again_after_the_leave_out_is_not_checked(conn) -> None:
    tracker = Tracker()
    _left_out(conn, tracker)
    conn.execute("UPDATE planner.health_problem SET last_seen = %s WHERE signature = 'sig-loud'", (NOW,))
    model = Model()

    assert _again(tracker, Emitted(), model) == [] and model.asked == []
