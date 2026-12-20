# Created by the meta-harness in run t-68bd6e7e663a:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""A goal's latest activity (planner/goal_activity.py). These run without Postgres."""

from meta_harness.planner import goal_activity

GOAL = {"id": "g", "updated_at": "2026-11-10T10:00:00+00:00"}


def test_a_goal_with_no_tasks_takes_its_updated_at():
    assert goal_activity.of(GOAL, []) == GOAL["updated_at"]


def test_a_task_whose_status_changed_after_the_goal_gives_that_later_time():
    tasks = [
        {"status_changed_at": "2026-11-09T10:00:00+00:00"},
        {"status_changed_at": "2026-11-11T10:00:00+00:00"},
        {"status_changed_at": None},
    ]
    assert goal_activity.of(GOAL, tasks) == "2026-11-11T10:00:00+00:00"


def test_tasks_older_than_the_goal_change_nothing():
    assert goal_activity.of(GOAL, [{"status_changed_at": "2026-11-01T10:00:00+00:00"}]) == GOAL["updated_at"]
