# Created by the meta-harness in run t-69986e9d6006:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Whether the Task Manager is about to retry a failed task (rules.retry_coming), and for how long it says so."""

from datetime import UTC, datetime, timedelta

from meta_harness.supervisor import rules
from meta_harness.supervisor.remedies.drive import Retry

OUTAGE = "TaskFailed: every candidate failed (3 runs)"
NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def _failed(ago: timedelta, **fields) -> dict:
    return {
        "status": "failed",
        "status_reason": OUTAGE,
        "status_changed_at": (NOW - ago).isoformat(),
        **fields,
    }


def _coming(task: dict, **kwargs) -> dict:
    return rules.retry_coming(task, NOW, **{"enabled": True, "failure": "transient", **kwargs})


def test_the_retry_is_coming_once_its_wait_has_passed_and_not_before():
    waiting = _coming(_failed(timedelta(minutes=1)))
    assert waiting == {"coming": False, "says": "", "until": None, "reason": ""}

    during = _coming(_failed(timedelta(minutes=6)))
    assert during["coming"] is True and during["says"] == "The Task Manager is retrying this task."
    due = NOW - timedelta(minutes=6) + rules.RETRY_WAITS[0]
    assert during["until"] == (due + rules.STARTS_WITHIN).isoformat()


def test_after_the_retry_the_task_is_queued_and_nothing_is_coming():
    queued = {**_failed(timedelta(minutes=6)), "status": "queued"}
    assert _coming(queued)["coming"] is False


def test_a_retry_that_never_happens_stops_applying_after_two_minutes_and_says_why():
    late = _coming(_failed(rules.RETRY_WAITS[0] + timedelta(minutes=2, seconds=1)))
    assert late == {"coming": False, "says": "", "until": None, "reason": rules.NOT_RETRIED}
    assert "2 minutes" in late["reason"]
    just_in_time = _coming(_failed(rules.RETRY_WAITS[0] + timedelta(minutes=1, seconds=59)))
    assert just_in_time["coming"] is True


def test_the_checks_are_those_of_the_retry_remedy_and_its_rules():
    ready = _failed(timedelta(minutes=6))
    assert _coming(ready, failure="permanent")["coming"] is False, "its own failure is not retried"
    assert _coming(_failed(timedelta(minutes=6), drives=3))["coming"] is False, "no tries left"
    assert _coming(_failed(timedelta(days=3)))["coming"] is False, "failed too long ago"
    assert _coming(ready, goal="canceled")["coming"] is False
    assert _coming(ready, autonomy="ask")["coming"] is False, "its goal asks first"
    second = _failed(timedelta(minutes=6), drives=1)
    assert _coming(second)["coming"] is False, "the second wait is longer"


def test_with_the_retry_remedy_turned_off_nothing_is_coming():
    assert Retry().enabled({}) is True
    assert Retry().enabled({"remedies": {"retry": 0}}) is False
    off = _coming(_failed(timedelta(minutes=6)), enabled=Retry().enabled({"remedies": {"retry": 0}}))
    assert off["coming"] is False and off["reason"] == ""
