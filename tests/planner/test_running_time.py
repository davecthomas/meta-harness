# Created by the meta-harness in run t-7a44fb0ad677:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""A goal's running time, worked out from its recorded times (VL-14718)."""

from datetime import UTC, datetime, timedelta

from meta_harness.planner import running_time

T0 = datetime(2025, 1, 1, 9, 0, tzinfo=UTC)


def at(minutes: float) -> datetime:
    return T0 + timedelta(minutes=minutes)


class Log:
    """A goal's records, built in order, as the event service would return them."""

    def __init__(self) -> None:
        self.events: list[dict] = []

    def _add(self, kind: str, minutes: float, payload: dict, task_id: str | None = None) -> "Log":
        self.events.append(
            {
                "position": len(self.events) + 1,
                "event_type": kind,
                "time_utc": at(minutes).isoformat(),
                "payload": payload,
                "task_id": task_id,
            }
        )
        return self

    def status(self, minutes: float, old: str, new: str) -> "Log":
        return self._add("goal_changed", minutes, {"changes": {"status": {"from": old, "to": new}}})

    def plan(self, minutes: float, task_id: str = "t-plan") -> "Log":
        return self._add("plan_requested", minutes, {"task_id": task_id})

    def created(self, minutes: float, task_id: str, status: str = "queued", task_type: str = "bug") -> "Log":
        return self._add("task_created", minutes, {"status": status, "task_type": task_type}, task_id)

    def task(self, minutes: float, task_id: str, old: str, new: str) -> "Log":
        return self._add("task_status_changed", minutes, {"from": old, "to": new}, task_id)


def goal(status: str, started: float | None = 0, **more) -> dict:
    return {"id": "g-1", "status": status, "started_at": None if started is None else at(started), **more}


def seconds(minutes: float) -> float:
    return minutes * 60


def run(goal_row: dict, log: Log, now: float) -> dict:
    return running_time.figure(goal_row, log.events, at(now))


def test_a_goal_with_a_plan_starts_at_its_first_planning_run():
    log = Log().status(0, "paused", "planning").plan(5).created(6, "t-plan").task(20, "t-plan", "running", "closed")
    log.status(30, "planning", "active")
    got = run(goal("active", started=0), log, now=60)
    # Time from 0 to 5, before the first planning run, does not count.
    assert got["running_seconds"] == seconds(55)
    assert got["running_since"] == at(5).isoformat()
    assert got["running_as_of"] == at(60).isoformat()


def test_a_goal_with_no_plan_starts_when_it_starts():
    log = Log().status(0, "paused", "active")
    got = run(goal("active", started=0), log, now=45)
    assert got["running_seconds"] == seconds(45)
    assert got["running_since"] == at(0).isoformat()


def test_a_goal_saved_and_started_later_does_not_count_the_time_it_was_saved():
    log = Log().status(120, "paused", "active")
    got = run(goal("active", started=120), log, now=150)
    assert got["running_seconds"] == seconds(30)
    assert got["running_since"] == at(120).isoformat()
    saved = run(goal("paused", started=None), Log(), now=150)
    assert saved["running_seconds"] == 0 and saved["running_since"] is None


def test_pauses_and_resumes_never_count_even_while_tasks_run_or_when_muxxy_paused():
    log = Log().status(0, "paused", "active").created(1, "t-1").task(2, "t-1", "queued", "running")
    log.status(10, "active", "paused")  # a person, while t-1 still runs
    log.status(20, "paused", "active")
    log.status(30, "active", "paused")  # Muxxy: the event is the same, whoever the actor is
    log.events[-1]["actor"] = "muxxy"
    log.status(40, "paused", "active")
    got = run(goal("active"), log, now=50)
    assert got["running_seconds"] == seconds(10 + 10 + 10)
    assert got["running_since"] == at(40).isoformat()
    paused = Log().status(0, "paused", "active").status(10, "active", "paused")
    assert run(goal("paused"), paused, now=500)["running_seconds"] == seconds(10)
    assert run(goal("paused"), paused, now=500)["running_since"] is None


def test_waits_for_approval_checks_review_and_budget_count():
    log = Log().status(0, "paused", "planning").plan(0).created(0, "t-plan")
    log.task(10, "t-plan", "running", "closed")  # the plan waits for approval
    log.status(20, "planning", "active").created(20, "t-1").task(21, "t-1", "queued", "running")
    log.task(30, "t-1", "running", "ready")  # checks and review
    log.task(40, "t-1", "ready", "review_unresolved")
    log.status(50, "active", "budget_exhausted")
    got = run(goal("budget_exhausted"), log, now=70)
    assert got["running_seconds"] == seconds(70)
    assert got["running_since"] == at(0).isoformat()


def test_it_stops_when_the_last_task_is_done_and_continues_when_more_work_starts():
    log = Log().status(0, "paused", "active").created(0, "t-1").created(0, "t-2")
    log.task(10, "t-1", "running", "closed")
    assert run(goal("active"), log, now=15)["running_seconds"] == seconds(15), "t-2 is still open"
    log.task(20, "t-2", "running", "closed")
    idle = run(goal("active"), log, now=90)
    assert idle["running_seconds"] == seconds(20) and idle["running_since"] is None
    log.created(60, "t-3")
    more = run(goal("active"), log, now=75)
    assert more["running_seconds"] == seconds(20 + 15)
    assert more["running_since"] == at(60).isoformat()


def test_a_failed_task_is_work_left_so_the_time_goes_on():
    log = Log().status(0, "paused", "active").created(0, "t-1").task(10, "t-1", "running", "failed")
    assert run(goal("active"), log, now=30)["running_seconds"] == seconds(30)


def test_met_and_canceled_stop_it_and_a_reopened_goal_continues_from_the_total():
    log = Log().status(0, "paused", "active").status(10, "active", "met")
    met = run(goal("met"), log, now=100)
    assert met["running_seconds"] == seconds(10) and met["running_since"] is None
    log.status(50, "met", "active")
    log.status(60, "active", "canceled")
    canceled = run(goal("canceled"), log, now=100)
    assert canceled["running_seconds"] == seconds(20) and canceled["running_since"] is None
    log.status(80, "canceled", "active")
    got = run(goal("active"), log, now=90)
    assert got["running_seconds"] == seconds(30) and got["running_since"] == at(80).isoformat()


def test_the_total_is_the_same_after_a_restart_because_it_comes_from_records():
    log = Log().status(0, "paused", "active").status(10, "active", "paused").status(20, "paused", "active")
    first = run(goal("active"), log, now=40)
    # A new process reads the same records again, with a copy of nothing the first one held.
    rebuilt = [dict(e) for e in log.events]
    second = running_time.figure(goal("active"), rebuilt, at(40))
    assert first == second
    assert first["running_seconds"] == seconds(30)


def test_an_older_goal_with_complete_records_has_a_figure_and_one_with_gaps_has_none():
    complete = Log().status(0, "paused", "active").status(10, "active", "paused").status(20, "paused", "active")
    assert run(goal("active"), complete, now=30)["running_seconds"] == seconds(20)

    # A pause with no record: the chain of changes breaks.
    broken = Log().status(0, "paused", "active").status(20, "paused", "active")
    # The goal is paused now but no record says so.
    unrecorded_pause = Log().status(0, "paused", "active")
    no_start = goal("active", started=None)
    for row, log in ((goal("active"), broken), (goal("paused"), unrecorded_pause), (no_start, Log())):
        got = run(row, log, now=30)
        assert got["running_seconds"] is None and got["running_since"] is None
        assert got["running_as_of"] == at(30).isoformat()
    # A goal with a start and no status changes at all is still readable.
    assert run(goal("active"), Log(), now=30)["running_seconds"] == seconds(30)
    # But one that is paused with a start and no pause on record is not.
    assert run(goal("paused"), Log(), now=30)["running_seconds"] is None


def test_a_planned_goal_with_no_planning_run_on_record_has_no_figure():
    """An older goal can have a plan and no plan_requested on record. Counting from started_at would leave its
    planning time out and still show as whole."""
    log = Log().status(30, "planning", "active")
    for planned in ({"plan_task_id": "t-plan"}, {"plan_approved_at": at(25)}):
        got = run(goal("active", started=30, **planned), log, now=60)
        assert got["running_seconds"] is None and got["running_since"] is None
    # With its planning run on record, the same goal has its figure.
    log = Log().plan(5).status(30, "planning", "active")
    assert run(goal("active", started=30, plan_approved_at=at(25)), log, now=60)["running_seconds"] == seconds(55)


def test_a_watching_goal_starts_when_it_starts_and_its_intakes_do_not_move_the_start():
    """A watching goal's first plan is saved with no planning run, and its intakes plan while it is active."""
    watching = {"plan_approved_at": at(0), "watch": {"repos": [], "since": at(0).isoformat(), "stopped_at": None}}
    log = Log().status(0, "planning", "active")
    assert run(goal("active", started=0, **watching), log, now=30)["running_seconds"] == seconds(30)
    log.plan(20, "t-intake").created(20, "t-intake", task_type="plan")
    got = run(goal("active", started=0, **watching), log, now=30)
    assert got["running_seconds"] == seconds(30) and got["running_since"] == at(0).isoformat()


def test_a_plan_review_task_is_planning_so_the_wait_for_approval_still_counts():
    """A review of the plan is a planning task with no plan_requested of its own. Taken for work, its end
    stopped the clock while the plan waited for approval."""
    log = Log().status(0, "paused", "planning").plan(0).created(0, "t-plan", task_type="plan")
    log.task(10, "t-plan", "running", "closed")
    log.created(12, "t-review", task_type="plan").task(15, "t-review", "running", "closed")
    got = run(goal("planning", started=None), log, now=40)
    assert got["running_seconds"] == seconds(40) and got["running_since"] == at(0).isoformat()


class Reader:
    """The event client's read, over a list of events."""

    def __init__(self, events: list[dict]) -> None:
        self.events = events

    def __call__(self, from_position=0, limit=500, **filters):
        return {"events": [e for e in self.events if e["position"] > from_position][:limit]}


def test_give_adds_the_fields_to_the_goal_and_leaves_them_empty_when_events_cannot_be_read():
    log = Log().status(0, "paused", "active")
    row = goal("active")
    running_time.give(row, Reader(log.events), at(10))
    assert row["running_seconds"] == seconds(10)
    assert row["running_since"] == at(0).isoformat()

    def broken(*args, **kwargs):
        raise OSError("event service down")

    other = goal("active")
    running_time.give(other, broken, at(10))
    assert other["running_seconds"] is None and other["running_since"] is None
    assert other["running_as_of"] == at(10).isoformat()


def test_a_goal_from_a_document_starts_at_its_first_review_before_any_plan():
    def review(log: Log, minutes: float, task_id: str) -> Log:
        log._add("document_review_started", minutes, {"task_id": task_id})
        return log.created(minutes, task_id, task_type="plan")

    reviewing = review(Log(), 0, "t-review-1")
    got = run(goal("reviewing", started=None), reviewing, now=5)
    assert got["running_seconds"] == seconds(5) and got["running_since"] == at(0).isoformat()

    log = review(Log(), 0, "t-review-1").task(10, "t-review-1", "running", "closed")
    log.created(10, "t-fix", task_type="docs").task(30, "t-fix", "ready", "closed")  # the fix merged
    review(log, 40, "t-review-2").task(50, "t-review-2", "running", "closed")
    log.status(50, "reviewing", "paused")  # it stopped after Improve
    stopped = run(goal("paused", started=None), log, now=90)
    assert stopped["running_seconds"] == seconds(30 + 10), "from its first review, less the wait for its next"
    assert stopped["running_since"] is None
