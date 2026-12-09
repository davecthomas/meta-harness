"""A logged problem's kind and priority (docs/technical-design.md, VL-15200)."""

from datetime import UTC, datetime, timedelta

from meta_harness.health import rules
from meta_harness.health.rules import Lines, Priority, Sighting

NOW = datetime(2026, 12, 4, 12, tzinfo=UTC)


def seen(hours_ago: float, level: str = "WARNING", service: str = "planner", count: int = 1, named=()) -> Sighting:
    return Sighting(NOW - timedelta(hours=hours_ago), service, level, count, tuple(named))


def test_the_cause_decides_the_kind_and_a_line_s_level_decides_nothing():
    error = [seen(1, "ERROR", named=("g-073fb2a27c1c",))]
    assert rules.kind("setup", error, outage=True) == rules.SETUP
    assert rules.kind("work", error, outage=False) == rules.WORK
    assert rules.kind("defect", [seen(1)], outage=False, now=NOW) == rules.DEFECT
    assert rules.kind(None, error, outage=True) == rules.OUTAGE
    assert rules.kind("outside", error, outage=True) == rules.OUTAGE
    # One ERROR from another system, or one that says nothing, is waited out: it is not Muxxy's code at fault.
    once = [seen(1, "ERROR", service="run service")]
    assert rules.kind("outside", once, outage=False, now=NOW) == rules.OUTAGE
    assert rules.kind(None, once, outage=False, now=NOW) == rules.OUTAGE
    one_task = [seen(1, named=("t-61885281a206",)), seen(3, named=("t-61885281a206",))]
    assert rules.kind(None, one_task, outage=False, now=NOW) == rules.WORK
    # A marked setup warning stays setup whatever it names.
    spread = [seen(n, named=(f"t-00000000000{n}",)) for n in (1, 2, 3)]
    assert rules.kind("setup", spread, outage=False, now=NOW) == rules.SETUP


def test_another_system_s_failure_is_muxxy_s_defect_only_while_it_goes_on_past_the_lines():
    lines = Lines(per_day=20, spread=3, hours=6)
    assert rules.kind("outside", [seen(1, count=19)], False, lines, NOW) == rules.OUTAGE
    assert rules.kind("outside", [seen(1, count=20)], False, lines, NOW) == rules.DEFECT
    spread = [seen(n, named=(f"t-00000000000{n}",)) for n in (1, 2, 3)]
    assert rules.kind("outside", spread, False, lines, NOW) == rules.DEFECT
    hourly = [seen(h + 0.2) for h in range(7)]
    assert rules.kind("outside", hourly, False, lines, NOW) == rules.DEFECT
    # It stays Muxxy's for the quiet day a high defect keeps, so it never flaps.
    was = Priority(rules.HIGH, rules.BY_LINES, NOW - timedelta(hours=5))
    assert rules.kind("outside", [seen(2)], False, lines, NOW, was) == rules.DEFECT
    gone = Priority(rules.HIGH, rules.BY_LINES, NOW - timedelta(hours=25))
    assert rules.kind("outside", [seen(2)], False, lines, NOW, gone) == rules.OUTAGE


def test_each_line_makes_a_defect_high_and_only_a_defect_has_a_priority():
    lines = Lines(per_day=20, spread=3, hours=6)
    assert rules.priority(rules.DEFECT, [seen(1, count=20)], lines, NOW).priority == rules.HIGH
    assert rules.priority(rules.DEFECT, [seen(1, count=19)], lines, NOW).priority == rules.NORMAL
    spread = [seen(n, named=(f"t-00000000000{n}",)) for n in (1, 2, 3)]
    assert rules.priority(rules.DEFECT, spread, lines, NOW).priority == rules.HIGH
    hourly = [seen(h + 0.2) for h in range(7)]
    assert rules.hours_on_end(hourly, NOW) >= 6
    assert rules.priority(rules.DEFECT, hourly, lines, NOW).priority == rules.HIGH
    # An hour free of it ends the run of hours.
    broken = [seen(0.2), seen(1.2), seen(4), seen(5), seen(6), seen(7)]
    assert rules.hours_on_end(broken, NOW) < 6
    assert rules.priority(rules.WORK, [seen(1, count=50)], lines, NOW) == Priority()


def test_a_defect_that_stopped_a_task_is_high_for_the_day_and_an_error_alone_is_not():
    lines = Lines()
    stopped = [seen(2, "ERROR", service="run service", named=("t-61885281a206",))]
    assert rules.priority(rules.DEFECT, stopped, lines, NOW, mark="defect") == Priority(rules.HIGH, rules.BY_TASK)
    # How loud a line is decides nothing: an ERROR naming no task, or one that says nothing of its cause.
    assert (
        rules.priority(rules.DEFECT, [seen(2, "ERROR", service="scheduler")], lines, NOW, mark="defect") == Priority()
    )
    assert rules.priority(rules.DEFECT, stopped, lines, NOW).priority == rules.NORMAL
    was = Priority(rules.HIGH, rules.BY_TASK)
    # The next day holds no such sighting: it falls at once, with no quiet day of its own.
    late = [seen(25, "ERROR", named=("t-61885281a206",))]
    assert rules.priority(rules.DEFECT, late, lines, NOW, was, mark="defect") == Priority()


def test_a_problem_the_lines_made_high_falls_only_after_a_day_under_all_of_them():
    lines = Lines()
    was = Priority(rules.HIGH, rules.BY_LINES)
    quiet = rules.priority(rules.DEFECT, [seen(2)], lines, NOW, was)
    assert quiet == Priority(rules.HIGH, rules.BY_LINES, NOW)
    later = NOW + timedelta(hours=23)
    assert rules.priority(rules.DEFECT, [seen(2)], lines, later, quiet).priority == rules.HIGH
    assert rules.priority(rules.DEFECT, [seen(2)], lines, NOW + timedelta(days=1), quiet) == Priority()
    # A line that holds again in the quiet day starts the day over.
    again = rules.priority(rules.DEFECT, [seen(0.1, count=25)], lines, later, quiet)
    assert again == Priority(rules.HIGH, rules.BY_LINES)


def test_a_work_mark_that_names_ten_tasks_in_a_week_is_muxxys():
    """Review of the marks fix: one template every task shares hid a bug failing many tasks as work."""
    nine = [seen(n, named=(f"t-0000000000{n:02d}",)) for n in range(9)]
    assert rules.kind("work", nine, outage=False) == rules.WORK
    ten = [*nine, seen(10, named=("t-000000000010",))]
    assert rules.kind("work", ten, outage=False) == rules.DEFECT


def test_a_failure_the_workflow_decided_is_work_and_one_of_no_known_kind_is_left_to_the_rules():
    from meta_harness.run_service.workflows import UNKNOWN_ERROR, _own_outcome

    assert _own_outcome("spend_limit_used")
    assert not _own_outcome(UNKNOWN_ERROR)
    assert not _own_outcome("run_system_down")


def test_a_setup_problem_that_goes_on_stays_setup_and_a_later_code_mistake_is_a_defect():
    """A missing setting a sysadmin has not fixed goes on for days and stays setup: the problem's kind comes from
    its newest line's mark, never from how long it went on. A later line with a code mistake in it marks it a
    defect, whatever place to fix it the problem was given before (docs/technical-design.md, "Creating a goal")."""
    every_hour = [seen(hours) for hours in range(0, 72)]
    assert rules.kind("setup", every_hour, outage=False, lines=Lines(), now=NOW) == "setup"
    assert rules.kind("defect", every_hour, outage=False, lines=Lines(), now=NOW) == "defect"
