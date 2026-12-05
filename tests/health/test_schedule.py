"""System health's schedule: its windows, their words, the save's check, and a bad one reading as closed."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from meta_harness.health import schedule

CHICAGO = ZoneInfo("America/Chicago")


def at(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, 7, hour, minute, tzinfo=CHICAGO)


def test_the_shipped_windows_are_7_pm_to_5_am_and_midnight_to_4_am_central():
    plan = schedule.SHIPPED
    assert [plan.in_off_hours(at(h)) for h in (18, 19, 23, 0, 4, 5)] == [False, True, True, True, True, False]
    assert [plan.in_quiet(at(h)) for h in (23, 0, 3, 4)] == [False, True, True, False]
    assert schedule.spans(plan, plan.off_hours) == "7 PM to 5 AM Chicago time"
    assert schedule.spans(plan, plan.quiet) == "midnight to 4 AM Chicago time"
    # The hours are the schedule's zone's, whatever zone the clock is read in.
    assert plan.in_off_hours(at(19).astimezone(ZoneInfo("UTC")))


def test_a_window_says_when_it_next_opens():
    plan = schedule.SHIPPED
    assert plan.opens(plan.off_hours, at(14, 30)) == at(19)
    assert plan.opens(plan.off_hours, at(21)) == at(21), "open now"
    assert plan.opens(plan.quiet, at(6)).day == 8
    assert schedule.CLOSED.opens(schedule.CLOSED.off_hours, at(21)) is None
    assert schedule.Window(9, 9).holds(3), "equal hours are all day"


def test_a_part_left_out_is_the_shipped_one_and_the_file_ships_the_schedule():
    from meta_harness.health import settings

    assert schedule.read(None) == schedule.SHIPPED
    assert schedule.read({"off_hours": {"from": 20, "to": 6}}).off_hours == schedule.Window(20, 6)
    assert schedule.read(settings.shipped()["schedule"]) == schedule.SHIPPED


@pytest.mark.parametrize(
    ("value", "named"),
    [
        ("nights", "schedule"),
        ({"timezone": "Mars/Olympus"}, "schedule.timezone"),
        ({"off_hours": {"from": 19}}, "schedule.off_hours"),
        ({"quiet": {"from": 0, "to": 24}}, "schedule.quiet"),
        ({"weekends": True}, "schedule.weekends"),
    ],
)
def test_a_bad_schedule_is_named_by_the_check_and_reads_as_closed(value, named):
    assert list(schedule.problems(value)) == [named]
    closed = schedule.read(value)
    assert closed == schedule.CLOSED and not closed.in_off_hours(at(23)) and not closed.in_quiet(at(1))


def test_only_a_sysadmin_goals_merge_waits_and_only_outside_off_hours():
    fix = {"audience": "sysadmin"}
    plan = schedule.SHIPPED
    assert schedule.merge_opens(fix, plan, at(14)) == "7 PM Chicago time"
    assert schedule.merge_opens(fix, plan, at(21)) == "", "in off hours it merges"
    assert schedule.merge_opens({"audience": None}, plan, at(14)) == "", "a user's goal merges at any hour"
    assert schedule.merge_opens(None, plan, at(14)) == ""
    # A schedule that cannot be used merges nothing early, and says what to fix.
    assert "fix the schedule" in schedule.merge_opens(fix, schedule.CLOSED, at(21))
