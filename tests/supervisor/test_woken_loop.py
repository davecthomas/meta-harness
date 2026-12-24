"""A turn of the Task Manager that an event started (loop.pass_once `woken`): which tasks it looks at, what it leaves
to the timer's turn, and what it reads again of a pull request."""

import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from psycopg.rows import dict_row

from meta_harness import db, outside
from meta_harness.passes import Woken
from meta_harness.planner import store as goal_store
from meta_harness.supervisor import diagnose, loop
from meta_harness.supervisor.loop import GRACE, Supervisor

from .test_blocked_by_kind import _record
from .test_loop import REPO, _goal, clean, migrated, world  # noqa: F401 - fixtures

pytestmark = pytest.mark.db


def _rows() -> dict[str, dict[str, Any]]:
    """Every standing as the database holds it, with its tries and when it was last looked at."""
    with db.connect(autocommit=True) as conn, conn.cursor(row_factory=dict_row) as cur:
        return {row["task_id"]: row for row in cur.execute("SELECT * FROM supervisor.standing").fetchall()}


def _woken(event_type: str = "task_status_changed", **event: Any) -> Woken:
    """What an event of the tail wakes the Task Manager for."""
    return Woken.by({"event_type": event_type, "goal_id": None, "payload": {}, **event})


async def test_a_woken_turn_saves_only_the_named_tasks_standing_and_forgets_none(world):  # noqa: F811
    supervisor, tasks, events, workflows, _ = world
    goal_id = _goal("active")
    named, moved, tried, gone = (tasks.add("running", goal_id=goal_id) for _ in range(4))
    workflows.states = {task["id"]: "running" for task in (named, moved, tried, gone)}
    await supervisor.pass_once()
    # Since the timer's turn: one failed, one lost its run, one was tried twice, and one closed.
    named.update(status="failed", status_reason="pi changed nothing")
    workflows.states[moved["id"]] = "ended"
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "UPDATE supervisor.standing SET attempts = 2, last_error = 'no answer', since = now() - interval '1 hour' "
            "WHERE task_id = %s",
            (tried["id"],),
        )
    gone["status"] = "closed"
    supervisor._reviews[gone["id"]] = kept = object()
    before, said = _rows(), len(events.emitted)

    found = await supervisor.pass_once(woken=_woken(task_id=named["id"], goal_id=goal_id))

    after = _rows()
    assert found.looked_at == 1 and found.errors == []
    assert after.pop(named["id"])["owner"] == "operator" and before.pop(named["id"])["owner"] == "workflow"
    assert after == before
    # Each event the turn recorded is about the named task. A stop names its task in its payload (stops.recorded).
    about = {fields.get("task_id") or payload["task"] for _, payload, fields in events.emitted[said:]}
    assert about == {named["id"]}
    assert "task_stopped" in {event_type for event_type, _, _ in events.emitted[said:]}
    assert supervisor._reviews[gone["id"]] is kept, "only the timer's turn knows what no task needs any more"
    await supervisor.pass_once()
    assert gone["id"] not in _rows() and gone["id"] not in supervisor._reviews


async def test_an_event_reaches_the_tasks_it_names_and_the_ones_that_wait_on_them(world):  # noqa: F811
    _, tasks, _, _, _ = world
    goal_id, other_goal, n = _goal("active"), _goal("active"), int(uuid.uuid4().hex, 16) % 10**12
    done_ref, open_ref, *others = (f"github:{REPO}#{n + i}" for i in range(5))
    done = tasks.add("closed", goal_id=goal_id, external_ref=done_ref)
    running = tasks.add("running", goal_id=goal_id, external_ref=open_ref)
    # By its link, which names what its issue says now, and by what it was made with.
    by_link = tasks.add("blocked", goal_id=goal_id, external_ref=others[0], depends_on=[])
    as_made = tasks.add("blocked", goal_id=goal_id, external_ref=others[1], depends_on=[done_ref])
    behind_open = tasks.add("blocked", goal_id=goal_id, external_ref=others[2], depends_on=[open_ref])
    elsewhere = tasks.add("running", goal_id=other_goal, repo="octo/other")
    with db.connect(autocommit=True) as conn:
        for task, waits in ((done, []), (running, []), (by_link, [done_ref]), (as_made, []), (behind_open, [])):
            goal_store.save_link(conn, task["external_ref"], goal_id, REPO, "open", waits, task["id"])
    found = [task for task in tasks.tasks.values() if task["status"] != "closed"]
    names = {
        task["id"]: name
        for name, task in {
            "running": running, "by link": by_link, "as made": as_made, "behind open": behind_open,
            "elsewhere": elsewhere,
        }.items()
    }  # fmt: skip

    def reached(event_type: str, **event: Any) -> set[str]:
        return {names[task_id] for task_id in loop.reached(_woken(event_type, **event), found, {})}

    # A task's event names its goal too, and reaches none of the goal's other tasks by that.
    assert reached("task_status_changed", task_id=done["id"], goal_id=goal_id) == {"by link", "as made"}
    assert reached("task_status_changed", task_id=running["id"], goal_id=goal_id) == {"running", "behind open"}
    assert reached("issue_closed", payload={"ref": done_ref}) == {"by link", "as made"}
    assert reached("issue_closed", payload={"ref": open_ref}) == {"running", "behind open"}
    status, budget = ({"changes": {name: {"from": "x", "to": "y"}}} for name in ("status", "max_usd"))
    assert reached("goal_changed", goal_id=other_goal, payload=status) == {"elsewhere"}
    assert reached("goal_changed", goal_id=goal_id, payload=status) == set(names.values()) - {"elsewhere"}
    assert reached("goal_changed", goal_id=goal_id, payload=budget) == set(), "only a task that waits for room hears it"
    # Only the checks of a base branch reach every task in its repo.
    assert reached("pull_request_merged", task_id=done["id"], payload={"repo": "octo/other"}) == {"by link", "as made"}
    assert reached("base_check_ran", payload={"repo": "Octo/Other"}) == {"elsewhere"}
    assert reached("config_changed") == set(names.values())
    # Two events in one turn: the repo of the one is not what the type of the other reaches.
    both = _woken("pull_request_merged", payload={"repo": "octo/other"}) | _woken(
        "base_check_ran", payload={"repo": "octo/none"}
    )
    assert loop.reached(both, found, {}) == set()


async def test_events_leave_a_wait_that_ends_by_itself_and_an_action_that_failed_to_the_timer(world):  # noqa: F811
    _, tasks, events, workflows, host = world
    asked: list[str] = []

    async def no_answer(reason: str) -> tuple[str, str, str, str]:
        asked.append(reason)
        raise diagnose.DiagnoseError("the gateway did not answer")

    supervisor = Supervisor(tasks, events, workflows, host, diagnoser=no_answer)
    start = datetime.now(UTC)
    unread = tasks.add(goal_id=_goal("active"), status_changed_at=start.isoformat(), **_record())
    refused = tasks.add("running")
    tasks.refuse = "the task service is down"
    await supervisor.pass_once(start)
    later = start + GRACE + timedelta(seconds=30)
    await supervisor.pass_once(later)
    before, times = _rows(), len(asked)
    assert before[unread["id"]]["situation"] == "failure_unread"
    assert "the task service is down" in before[refused["id"]]["last_error"]
    # The provider answers again, so only what is left to the timer keeps the model from being asked.
    outside.forget()

    for _ in range(20):
        for woken in (_woken(task_id=unread["id"]), _woken(task_id=refused["id"]), _woken("config_changed")):
            assert (await supervisor.pass_once(later, woken)).looked_at == 0

    assert len(asked) == times and _rows() == before
    assert (await supervisor.pass_once(later)).looked_at == 2
    assert len(asked) == times + 1


async def test_an_events_turn_reads_the_named_tasks_pull_request_again(world):  # noqa: F811
    supervisor, tasks, _, _, host = world
    url = f"https://github.com/{REPO}/pull"
    merged, other = tasks.add("ready", pr_url=f"{url}/11"), tasks.add("ready", pr_url=f"{url}/12")
    host.pulls = {11: "open", 12: "open"}
    await supervisor.pass_once()
    host.pulls = {11: "merged", 12: "merged"}
    await supervisor.pass_once()
    assert (merged["status"], other["status"]) == ("ready", "ready"), "the timer's turn reads each after a while"

    await supervisor.pass_once(woken=_woken("pull_request_merged", task_id=merged["id"]))

    assert (merged["status"], other["status"]) == ("closed", "ready")


async def test_a_check_of_the_base_reads_again_only_the_merges_that_wait_for_it(world):  # noqa: F811
    supervisor, tasks, _, _, _ = world
    waits, clean_one, elsewhere = tasks.add("ready"), tasks.add("ready"), tasks.add("ready", repo="octo/other")
    hows = {waits["id"]: "base_failing", clean_one["id"]: "clean", elsewhere["id"]: "base_failing"}
    supervisor._mergeable = {
        task_id: loop._Mergeable(at=time.monotonic(), how=how, missing=(), stopped=()) for task_id, how in hows.items()
    }

    supervisor._forget_stale(_woken("base_check_ran", payload={"repo": REPO.upper()}), [waits, clean_one, elsewhere])

    assert set(supervisor._mergeable) == {clean_one["id"], elsewhere["id"]}
    supervisor._forget_stale(_woken("pull_request_merged", payload={"repo": "octo/other"}), [elsewhere])
    assert elsewhere["id"] in supervisor._mergeable, "a merge says nothing of the branch's checks"
