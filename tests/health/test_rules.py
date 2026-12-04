"""A logged problem's kind and priority (docs/specs/system-health.md, VL-15200)."""

from datetime import UTC, datetime, timedelta

from meta_harness.health import rules
from meta_harness.health.rules import Lines, Priority, Sighting

NOW = datetime(2026, 12, 4, 12, tzinfo=UTC)


def seen(hours_ago: float, level: str = "WARNING", service: str = "planner", count: int = 1, named=()) -> Sighting:
    return Sighting(NOW - timedelta(hours=hours_ago), service, level, count, tuple(named))


def test_a_mark_wins_then_an_outage_then_the_work_it_names_and_everything_else_is_a_defect():
    error = [seen(1, "ERROR", named=("g-073fb2a27c1c",))]
    assert rules.kind("setup", error, outage=True) == rules.SETUP
    assert rules.kind("work", error, outage=False) == rules.WORK
    assert rules.kind(None, error, outage=True) == rules.OUTAGE
    # An unmarked error is a defect even when it names one goal: the update-cap error in the spec's Why.
    assert rules.kind(None, error, outage=False) == rules.DEFECT
    one_task = [seen(1, named=("t-61885281a206",)), seen(3, named=("t-61885281a206",))]
    assert rules.kind(None, one_task, outage=False) == rules.WORK
    # A warning that names nothing, or names three different tasks in a week, is a defect.
    assert rules.kind(None, [seen(1)], outage=False) == rules.DEFECT
    spread = [seen(n, named=(f"t-00000000000{n}",)) for n in (1, 2, 3)]
    assert rules.kind(None, spread, outage=False) == rules.DEFECT
    # A warning one of whose messages named nothing does not all belong to that work.
    assert rules.kind(None, [seen(1, named=("t-61885281a206",)), seen(2)], outage=False) == rules.DEFECT
    # A marked setup warning stays setup whatever it names.
    assert rules.kind("setup", spread, outage=False) == rules.SETUP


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


def test_a_scheduler_or_run_service_error_in_the_day_makes_it_high_and_that_ends_with_the_day():
    lines = Lines()
    stopped = [seen(2, "ERROR", service="scheduler")]
    assert rules.priority(rules.DEFECT, stopped, lines, NOW) == Priority(rules.HIGH, rules.BY_ERROR)
    assert rules.priority(rules.DEFECT, [seen(2, "ERROR", service="planner")], lines, NOW).priority == rules.NORMAL
    was = Priority(rules.HIGH, rules.BY_ERROR)
    # The next day holds no such line: it falls at once, with no quiet day of its own.
    assert rules.priority(rules.DEFECT, [seen(25, "ERROR", service="run service")], lines, NOW, was) == Priority()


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
    from meta_harness.run_service.workflows import UNKNOWN_ERROR, _outcome_mark

    assert _outcome_mark("spend_limit_used") == {"problem": "work"}
    assert _outcome_mark(UNKNOWN_ERROR) == {}
    assert _outcome_mark("run_system_down") == {}
