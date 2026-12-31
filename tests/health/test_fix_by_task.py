# ruff: noqa: F811 - the conn fixture is imported from test_store
"""Muxxy tests each System health fix by the task that worked on its issue, whatever goal took the issue in: a goal
that watches System health's label, a person's goal, or one of System health's own (health/verifying.py). The goal and
its issue's link are the planner's own rows, the task is the task service's row, and the tracker, the code host and
the event service are fakes."""

import asyncio
import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any

import psycopg
import pytest

from meta_harness.health import authorization, decisions, filing, rules, store, verifying
from meta_harness.health.settings import LABEL
from meta_harness.planner import repos
from meta_harness.planner import store as planner_store
from meta_harness.trackers.base import DONE, TODO, Issue

from .test_filing import Tracker as FilingTracker
from .test_store import NOW, conn, migrated  # noqa: F401
from .test_verifying import PR, REF, REPO, SHA, Events, Host, Tracker, _sighting, run

pytestmark = pytest.mark.db

# When the self-healing goal took in the issue, and when its task merged the fix.
TAKEN = NOW - timedelta(days=3)
MERGED = TAKEN + timedelta(hours=2)
DEPLOYED = MERGED + timedelta(hours=1)


@pytest.fixture(autouse=True)
def deploy_check(monkeypatch: pytest.MonkeyPatch, conn) -> None:
    """The repo names its deploy check, and the sightings are read up to now."""
    monkeypatch.setattr(repos, "settings", lambda name: repos.Repo(name, "github", [], "Deploy"))
    conn.execute("UPDATE planner.health_cursor SET read_through = %s", (NOW + timedelta(days=30),))


def _forget_the_issue(conn) -> None:
    """No goal holds this module's issues: the goals that took them in end, and their links go."""
    held = "SELECT goal_id FROM planner.issue_link WHERE ref LIKE %s"
    conn.execute(f"UPDATE planner.goal SET status = 'canceled' WHERE id IN ({held})", (f"{REF}%",))
    conn.execute("DELETE FROM planner.issue_link WHERE ref LIKE %s", (f"{REF}%",))


@pytest.fixture(autouse=True)
def issue_held_by_no_goal(conn):
    """Each test starts with its issue in no goal, and leaves it so for the tests of other modules that file it."""
    _forget_the_issue(conn)
    yield
    _forget_the_issue(conn)


def _filed(conn, signature: str = "sig-a", ref: str = REF, **row: Any) -> str:
    """A high defect filed as its issue, with System health's label on it."""
    conn.execute(
        "INSERT INTO planner.health_problem (signature, service, logger, level, message, kind, priority, state, "
        "first_seen, last_seen, issue_ref, issue_labeled) VALUES (%s, 'planner', 'meta_harness.planner', 'ERROR', "
        "'the update failed', 'defect', 'high', 'filed', %s, %s, %s, true)",
        (signature, TAKEN - timedelta(days=1), TAKEN, ref),
    )
    for column, value in row.items():
        conn.execute(f"UPDATE planner.health_problem SET {column} = %s WHERE signature = %s", (value, signature))
    return signature


def _watching(conn) -> str:
    """An open goal that watches System health's label, as the label watch made it."""
    goal = planner_store.create(
        conn,
        "root@example.com",
        planner_store.NewGoal(
            statement="Fix what System health files", repos=[REPO], label=LABEL, watch={"repos": [REPO]}
        ),
    )
    # Its plan is approved, so it works on what it takes in.
    conn.execute("UPDATE planner.goal SET status = 'active', plan_approved_at = now() WHERE id = %s", (goal["id"],))
    return str(goal["id"])


def _take_in(conn, goal_id: str, ref: str = REF) -> None:
    """The label watch takes the labeled issue into its goal (label_watch._add)."""
    assert planner_store.add_refs(conn, goal_id, [(ref, REPO)], picked=False) == [ref]


def _task(conn, goal_id: str, ref: str = REF, status: str = "running") -> str:
    """The goal's sweep makes the issue's task, and the link holds it."""
    task_id = f"t-{uuid.uuid4().hex[:12]}"
    conn.execute(
        "INSERT INTO tasks.task (id, caller, external_ref, repo, task_type, goal_id, priority, title, description, "
        "acceptance_checks, status) VALUES (%s, 'planner', %s, %s, 'bug', %s, 0, 'Fix the update', 'Do it.', '[]', %s)",
        (task_id, f"{ref}-{task_id}", REPO, goal_id, status),
    )
    conn.execute("UPDATE planner.issue_link SET task_id = %s WHERE ref = %s", (task_id, ref))
    return task_id


def _status(conn, task_id: str, status: str) -> None:
    conn.execute("UPDATE tasks.task SET status = %s WHERE id = %s", (status, task_id))


def _merge(events: Events, task_id: str, sha: str = SHA, at=MERGED, pr: str = PR) -> None:
    """The task's pull request merged, as the run service or the planner's sweep records it."""
    events.stored.append(
        {"position": len(events.stored) + 1, "event_type": "pull_request_merged", "task_id": task_id,
         "time_utc": at.isoformat(), "payload": {"pr_url": pr, "head_sha": "h" * 40, "merge_sha": sha}}
    )  # fmt: skip


def _row(conn, signature: str = "sig-a") -> dict[str, Any]:
    return store.one(conn, signature, NOW)["row"]


def _moves(events: Events) -> list[tuple[str, str, str]]:
    return [(p["from"], p["state"], p["reason"]) for t, p in events.emitted if t == "health_problem_changed"]


def _fixed(conn, events: Events) -> tuple[str, str]:
    """A filed problem the self-healing goal took in, whose task merged its fix. Returns the goal and the task."""
    _filed(conn)
    goal = _watching(conn)
    _take_in(conn, goal)
    assert verifying.follow_tasks(events, TAKEN) == ["sig-a"]
    task = _task(conn, goal)
    _merge(events, task)
    _status(conn, task, "closed")
    assert verifying.follow_tasks(events, MERGED + timedelta(minutes=5)) == ["sig-a"]
    return goal, task


def test_a_problem_whose_issue_the_self_healing_goal_takes_in_moves_to_fixing_and_links_its_task(conn) -> None:
    _filed(conn)
    goal = _watching(conn)
    events = Events()
    # No goal holds its issue: it stays filed.
    assert verifying.follow_tasks(events, TAKEN) == []
    _take_in(conn, goal)
    assert verifying.follow_tasks(events, TAKEN) == ["sig-a"]
    row = _row(conn)
    assert (row["state"], row["goal_id"], row["goal_started_at"], row["fix_task_id"]) == (
        rules.FIXING, goal, TAKEN, None,
    )  # fmt: skip
    # Its plan makes the issue's task: the row names it, and the Health page links it.
    task = _task(conn, goal)
    assert verifying.follow_tasks(events, TAKEN + timedelta(minutes=5)) == []
    assert _row(conn)["fix_task_id"] == task
    shown = store.one(conn, "sig-a", NOW)
    assert (shown["state"], shown["task_id"], shown["goal_id"]) == (rules.FIXING, task, goal)
    assert shown["buttons"] == ["dismiss", "open_logs"]
    assert _moves(events) == [
        (rules.FILED, rules.FIXING, f"goal {goal} took in its issue"),
        (rules.FIXING, rules.FIXING, f"task {task} works on its issue"),
    ]


@pytest.fixture(params=[decisions.GENERATION, "legacy"])
def switched(conn: psycopg.Connection, request: pytest.FixtureRequest) -> Iterator[psycopg.Connection]:
    conn.execute(
        "UPDATE planner.health_generation SET live=%s, run_id=%s, switched_at=%s", (request.param, uuid.uuid4(), TAKEN)
    )
    try:
        yield conn
    finally:
        conn.execute("UPDATE planner.health_generation SET live='legacy', run_id=NULL, switched_at=NULL")


def test_a_switch_keeps_a_merge_without_granting_verification(switched: psycopg.Connection) -> None:
    _, task = _fixed(switched, Events())
    row = _row(switched)
    assert (row["state"], row["fix_task_id"], row["fix_sha"]) == (rules.FIX_MERGED, task, SHA)
    with pytest.raises(authorization.Stale):
        verifying._update("sig-a", rules.FIX_MERGED, "verified_commented = true", ())
    assert not _row(switched)["verified_commented"]


def test_a_merge_cannot_replace_a_newer_repair_while_reading_events(
    conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    _filed(conn)
    goal = _watching(conn)
    _take_in(conn, goal)
    events = Events()
    assert verifying.follow_tasks(events, TAKEN) == ["sig-a"]
    task = _task(conn, goal, status="closed")
    _merge(events, task)
    merge_of = verifying.merge_of

    def restart(events: Events, tasks: list[str], since: datetime | None) -> verifying.Merge | None:
        conn.execute("UPDATE planner.health_problem SET goal_started_at=%s WHERE signature='sig-a'", (NOW,))
        return merge_of(events, tasks, since)

    monkeypatch.setattr(verifying, "merge_of", restart)
    assert verifying.follow_tasks(events, NOW) == []
    row = _row(conn)
    assert (row["state"], row["goal_started_at"], row["fix_sha"]) == (rules.FIXING, NOW, None)


def test_an_already_running_repair_can_fail_and_set_its_hold_after_a_switch(switched: psycopg.Connection) -> None:
    _filed(switched)
    goal = _watching(switched)
    _take_in(switched, goal)
    events = Events()
    assert verifying.follow_tasks(events, TAKEN) == ["sig-a"]
    task = _task(switched, goal)
    assert verifying.follow_tasks(events, TAKEN + timedelta(minutes=1)) == []
    assert _row(switched)["fix_task_id"] == task
    _status(switched, task, "failed")
    assert verifying.follow_tasks(events, NOW) == ["sig-a"]
    row = _row(switched)
    assert (row["state"], row["auto_failed_at"], row["goal_ended_status"]) == (rules.FILED, NOW, "failed")
    assert not store.labeled(row)


def test_its_tasks_merge_moves_it_to_fix_merged_then_verified_after_the_deploy_and_a_quiet_day(conn) -> None:
    events = Events()
    goal, task = _fixed(conn, events)
    row = _row(conn)
    assert (row["state"], row["fix_sha"], row["fix_pr_url"], row["fix_task_id"], row["fix_repo"]) == (
        rules.FIX_MERGED, SHA, PR, task, REPO,
    )  # fmt: skip
    # The goal watches on: it stays the one that worked the fix.
    assert row["fix_merged_at"] == MERGED and row["goal_id"] == goal
    assert _moves(events)[-1] == (rules.FIXING, rules.FIX_MERGED, f"{PR} merged")
    shown = store.one(conn, "sig-a", NOW)
    assert shown["task_id"] == task and shown["fix"]["pr_url"] == PR
    # The deploy check passed an hour after the merge, and a day went by with no sighting: the issue is done.
    tracker = Tracker(state="open")
    host = Host({SHA: [run("Deploy", done=DEPLOYED)]})
    asyncio.run(verifying.advance(tracker, events, host, DEPLOYED + timedelta(hours=25)))
    row = _row(conn)
    assert (row["state"], row["deployed_at"]) == (rules.VERIFIED, DEPLOYED)
    assert tracker.moves == [(REF, DONE)] and tracker.comments[0][1].startswith("System health verified this fix")
    # A verified fix stays verified, whatever the task does after.
    assert verifying.follow_tasks(events, NOW) == []


def test_a_sighting_after_the_deploy_regresses_it_reopens_the_issue_without_the_label_and_the_goal_leaves_it(
    conn,
) -> None:
    events = Events()
    goal, _ = _fixed(conn, events)
    conn.execute(
        "UPDATE planner.health_problem SET deployed_at = %s, deploy_check = 'Deploy' WHERE signature = 'sig-a'",
        (DEPLOYED,),
    )
    _sighting(conn, DEPLOYED + timedelta(hours=2), count=3)
    tracker = Tracker()
    asyncio.run(verifying.advance(tracker, events, Host(), DEPLOYED + timedelta(hours=4)))
    row = _row(conn)
    assert (row["state"], row["regressed_count"], row["goal_id"], row["goal_ended_id"]) == (
        rules.FILED, 1, None, goal,
    )  # fmt: skip
    # The goal whose task fixed it still holds the issue, so the issue opens again, losing the label first.
    assert tracker.moves == [(REF, f"-{LABEL}"), (REF, TODO)] and row["issue_labeled"] is False
    assert "came back after its fix was deployed" in tracker.comments[0][1]
    assert store.auto_hold(row) and not store.labeled(row)
    # Its task ended with its merge, so the goal works on it no more: a sysadmin decides on the next fix.
    assert verifying.follow_tasks(events, NOW) == [] and _row(conn)["state"] == rules.FILED
    shown = store.one(conn, "sig-a", NOW)
    assert shown["refiled"] == "regressed" and shown["goal_ended"]["says"] == "merged a fix that did not hold."


@pytest.mark.parametrize("ended", ["failed", "canceled", "closed"])
def test_a_task_that_ends_without_a_merged_change_holds_the_problem_and_its_issue_loses_the_label(
    conn, ended: str
) -> None:
    ref = "jira:VL-100"
    # Its issue was read a moment ago, and told its news: nothing is due at the next follow but the label.
    _filed(conn, ref=ref, issue_read_at=NOW - timedelta(minutes=5), noted_at=NOW - timedelta(minutes=5))
    tracker = FilingTracker()
    tracker.issues[ref] = Issue(ref, REPO, 100, "t", "b", [LABEL], "open")
    goal = _watching(conn)
    _take_in(conn, goal, ref)
    events = Events()
    assert verifying.follow_tasks(events, NOW - timedelta(hours=1)) == ["sig-a"]
    task = _task(conn, goal, ref, status=ended)
    assert verifying.follow_tasks(events, NOW) == ["sig-a"]
    row = _row(conn)
    assert (row["state"], row["goal_id"], row["goal_ended_id"], row["goal_ended_status"], row["fix_task_id"]) == (
        rules.FILED, None, goal, ended, task,
    )  # fmt: skip
    assert row["auto_failed_at"] == NOW and row["issue_read_at"] is None
    assert store.auto_hold(row) == ("its last fix ended without a merged change, so a sysadmin decides on the next one")
    assert _moves(events)[-1] == (rules.FIXING, rules.FILED, f"task {task} ended without a merged change")
    # This pass's follow reads the issue at once, and takes the label off: a goal that watches it leaves it alone.
    asyncio.run(filing.follow(tracker, NOW, events))
    assert tracker.relabeled == [(ref, "-", LABEL)] and tracker.issues[ref].labels == []
    assert _row(conn)["issue_labeled"] is False
    # The goal still holds the issue with its ended task: the problem stays filed, held, and moves no more.
    assert verifying.follow_tasks(events, NOW + timedelta(hours=1)) == []
    shown = store.one(conn, "sig-a", NOW)
    assert (shown["task_id"], shown["goal_ended"]["status"]) == (task, ended)
    assert shown["goal_ended"]["says"] == "ended without a merged change."
    # The self-healing goal is no sysadmin goal here, so no record names it: only the sysadmin reads them.
    assert all("goal_id" not in p for t, p in events.emitted if t == "health_problem_changed")
    # A person who sends the task back to work moves the problem to fixing again.
    _status(conn, task, "queued")
    assert verifying.follow_tasks(events, NOW + timedelta(hours=2)) == ["sig-a"]
    assert _row(conn)["state"] == rules.FIXING


def test_a_task_opened_again_or_an_issue_the_watch_opens_again_sends_a_fix_merged_problem_back_to_fixing(
    conn,
) -> None:
    events = Events()
    goal, task = _fixed(conn, events)
    # The task is made over: the merge kept is forgotten, and only a merge after this counts.
    _status(conn, task, "queued")
    again = MERGED + timedelta(hours=5)
    assert verifying.follow_tasks(events, again) == ["sig-a"]
    row = _row(conn)
    assert (row["state"], row["fix_sha"], row["fix_task_id"], row["goal_started_at"]) == (
        rules.FIXING, None, task, again,
    )  # fmt: skip
    assert _moves(events)[-1] == (rules.FIX_MERGED, rules.FIXING, "a goal took up its issue again")
    # It closes with no new merge: the first merge was an earlier fix's, so nothing merged.
    _status(conn, task, "closed")
    assert verifying.follow_tasks(events, again + timedelta(hours=1)) == ["sig-a"]
    assert (_row(conn)["state"], _row(conn)["auto_failed_at"]) == (rules.FILED, again + timedelta(hours=1))
    conn.execute("UPDATE planner.health_problem SET auto_failed_at = NULL WHERE signature = 'sig-a'")
    # The label watch opens its closed link again, with no task, as it does for a reopened labeled issue.
    conn.execute("UPDATE planner.issue_link SET state = 'closed' WHERE ref = %s", (REF,))
    assert planner_store.reopen_link(conn, goal, REF)
    assert verifying.follow_tasks(events, again + timedelta(hours=2)) == ["sig-a"]
    assert (_row(conn)["state"], _row(conn)["fix_task_id"]) == (rules.FIXING, None)
    # The task made over merges a new fix: it replaces the one kept.
    _status(conn, task, "closed")
    conn.execute("UPDATE planner.issue_link SET task_id = %s WHERE ref = %s", (task, REF))
    _merge(events, task, "c" * 40, again + timedelta(hours=3))
    assert verifying.follow_tasks(events, again + timedelta(hours=4)) == ["sig-a"]
    assert (_row(conn)["state"], _row(conn)["fix_sha"]) == (rules.FIX_MERGED, "c" * 40)


def test_a_persons_goal_that_takes_in_the_issue_fixes_it_the_same_way(conn) -> None:
    _filed(conn)
    new = planner_store.NewGoal(statement="Fix the update", repos=[REPO], label=None)
    goal = planner_store.create(conn, "ana@example.com", new)
    planner_store.add_refs(conn, goal["id"], [(REF, REPO)])
    events = Events()
    assert verifying.follow_tasks(events, TAKEN) == ["sig-a"]
    task = _task(conn, goal["id"])
    _merge(events, task)
    _status(conn, task, "closed")
    assert verifying.follow_tasks(events, MERGED) == ["sig-a"]
    row = _row(conn)
    assert (row["state"], row["goal_id"], row["fix_task_id"]) == (rules.FIX_MERGED, goal["id"], task)


def test_a_goal_that_lets_the_issue_go_before_any_task_files_it_again_unheld(conn) -> None:
    _filed(conn)
    goal = _watching(conn)
    _take_in(conn, goal)
    events = Events()
    verifying.follow_tasks(events, TAKEN)
    # Its plan left the issue out: no change was tried, so nothing holds the problem.
    planner_store.drop_ref(conn, goal, REF)
    assert verifying.follow_tasks(events, TAKEN + timedelta(hours=1)) == ["sig-a"]
    row = _row(conn)
    assert (row["state"], row["goal_ended_id"], row["goal_ended_status"], row["auto_failed_at"]) == (
        rules.FILED, goal, store.LET_GO, None,
    )  # fmt: skip
    assert store.labeled(row)
    assert _moves(events)[-1] == (rules.FIXING, rules.FILED, "its goal let its issue go with no merged fix")
    shown = store.one(conn, "sig-a", NOW)
    assert (shown["task_id"], shown["goal_ended"]["says"]) == ("", "let its issue go without a fix.")


def test_a_merge_waits_for_every_task_of_a_split_issue_and_the_newest_counts(conn) -> None:
    _filed(conn)
    goal = _watching(conn)
    _take_in(conn, goal)
    events = Events()
    verifying.follow_tasks(events, TAKEN)
    # The goal split the issue in two parts, each with its own task.
    parts = [f"{REF}-part-{n}" for n in (1, 2)]
    planner_store.add_refs(conn, goal, [(part, REPO) for part in parts])
    conn.execute("UPDATE planner.issue_link SET split_into = %s WHERE ref = %s", (parts, REF))
    first, second = (_task(conn, goal, part) for part in parts)
    _merge(events, first, "1" * 40)
    _status(conn, first, "closed")
    # One part still runs: the fix is under way.
    assert verifying.follow_tasks(events, MERGED) == [] and _row(conn)["fix_task_id"] == first
    _merge(events, second, "2" * 40, MERGED + timedelta(minutes=30))
    _status(conn, second, "closed")
    assert verifying.follow_tasks(events, MERGED + timedelta(hours=1)) == ["sig-a"]
    assert (_row(conn)["state"], _row(conn)["fix_sha"], _row(conn)["fix_task_id"]) == (
        rules.FIX_MERGED, "2" * 40, second,
    )  # fmt: skip


def test_a_tasks_merges_that_cannot_be_read_wait_for_the_next_pass(conn, caplog) -> None:
    class Down(Events):
        def read(self, from_position: int = 0, limit: int = 500, **filters: str) -> dict:
            raise RuntimeError("the event service did not answer")

    _filed(conn)
    goal = _watching(conn)
    _take_in(conn, goal)
    verifying.follow_tasks(Events(), TAKEN)
    task = _task(conn, goal, status="closed")
    assert verifying.follow_tasks(Down(), MERGED) == [] and _row(conn)["state"] == rules.FIXING
    assert f"could not read the merges of task {task}" in caplog.text
    # With no events at all, it waits too.
    assert verifying.follow_tasks(None, MERGED) == [] and _row(conn)["state"] == rules.FIXING


def test_the_goal_that_holds_an_issue_is_named_when_it_is_not_the_one_that_fixed_it(conn) -> None:
    assert verifying._holder(REF, "g-0000000000aa") == ""
    goal = _watching(conn)
    _take_in(conn, goal)
    assert (verifying._holder(REF, "g-0000000000aa"), verifying._holder(REF, goal)) == (goal, "")
    # A goal that let the issue go holds it no longer.
    planner_store.drop_ref(conn, goal, REF)
    assert verifying._holder(REF, "g-0000000000aa") == ""


def test_the_titles_of_the_goals_and_tasks_a_problem_names_are_read_by_id(conn) -> None:
    titled, untitled = _watching(conn), _watching(conn)
    conn.execute("UPDATE planner.goal SET title = 'Fix what is filed' WHERE id = %s", (titled,))
    task = _task(conn, titled)
    conn.execute("UPDATE tasks.task SET name = 'the update' WHERE id = %s", (task,))
    named = [titled, untitled, task, "t-000000000000"]
    assert filing.titles(named) == {titled: "Fix what is filed", task: "Fix the update"}
    assert filing.titles(named, with_names=True)[task] == "Fix the update · the update"
