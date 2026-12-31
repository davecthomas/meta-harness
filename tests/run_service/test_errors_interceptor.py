# Created by the meta-harness in run t-d3096870dfea:run-1 on harness:pi-lean/claude:claude-opus-5-5.

"""The activity edge logs each failed attempt once, naming the activity, the task and the cause (VL-15523).

The Temporal SDK's own line for a failed attempt names none of them, so System health saw every failure of every
activity as one problem. These drive the interceptor with a fake next interceptor and a patched activity.info().
"""

import asyncio
import logging
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError, CancelledError

from meta_harness import errors, problems
from meta_harness.events import problem
from meta_harness.run_service import errors_interceptor

TASK = "t-0123456789ab"


class _Next:
    """The next interceptor: returns its value, or raises its error."""

    def __init__(self, outcome: Any) -> None:
        self.outcome = outcome

    async def execute_activity(self, input: Any) -> Any:
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome


def _info(attempt: int = 1, most: int = 5, policy: RetryPolicy | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        activity_type="run_task",
        activity_id="57",
        workflow_id=TASK,
        workflow_run_id="first-execution",
        attempt=attempt,
        retry_policy=policy or RetryPolicy(maximum_attempts=most),
    )


async def _run(monkeypatch: pytest.MonkeyPatch, outcome: Any, info: SimpleNamespace) -> Any:
    monkeypatch.setattr(errors_interceptor.activity, "info", lambda: info)
    inbound = errors_interceptor._Inbound(_Next(outcome))  # type: ignore[arg-type]
    return await inbound.execute_activity(SimpleNamespace())  # type: ignore[arg-type]


def _loud(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.levelno >= logging.WARNING]


async def test_an_activity_that_returns_logs_nothing(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    assert await _run(monkeypatch, "done", _info()) == "done"
    assert _loud(caplog) == []


async def test_an_attempt_tried_again_is_one_warning_that_names_it_and_is_not_reported(monkeypatch, caplog):
    err = OSError("disk full")
    with pytest.raises(OSError) as raised:
        await _run(monkeypatch, err, _info(attempt=2, most=5))
    assert raised.value is err
    [record] = _loud(caplog)
    text = record.getMessage()
    assert record.levelno == logging.WARNING
    assert "run_task" in text and TASK in text and "disk full" in text and "2 of 5" in text
    assert problems.NAMED.findall(text) == [TASK]
    assert problems.reportable(record) is False


async def test_a_retry_with_no_limit_is_a_warning(monkeypatch, caplog):
    with pytest.raises(OSError):
        await _run(monkeypatch, OSError("disk full"), _info(attempt=40, most=0))
    [record] = _loud(caplog)
    assert record.levelno == logging.WARNING and "try 40 and" in record.getMessage()


async def test_the_last_try_is_one_error_with_a_mark_and_the_task(monkeypatch, caplog):
    err = ValueError("bad plan")
    with pytest.raises(ValueError) as raised:
        await _run(monkeypatch, err, _info(attempt=5, most=5))
    assert raised.value is err
    [record] = _loud(caplog)
    text = record.getMessage()
    assert record.levelno == logging.ERROR
    assert "run_task" in text and TASK in text and "bad plan" in text and "5 of 5" in text
    assert record.problem == "work"  # type: ignore[attr-defined]
    assert problems.mark(record) == "work"
    assert problems.reportable(record) is True


async def test_a_family_error_keeps_its_kind_s_mark_and_leaves_as_its_application_error(monkeypatch, caplog):
    err = errors.SettingError("No model key is saved.")
    with pytest.raises(ApplicationError) as raised:
        await _run(monkeypatch, err, _info(attempt=1, most=5))
    assert raised.value.__cause__ is err
    assert (raised.value.type, raised.value.non_retryable) == ("SettingError", True)
    [record] = _loud(caplog)
    assert record.levelno == logging.ERROR and TASK in record.getMessage()
    assert problems.mark(record) == "setup"
    assert problems.reportable(record) is True


async def test_the_activity_and_its_report_name_the_same_final_operation(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    info = _info(attempt=5)
    with pytest.raises(ApplicationError) as raised:
        await _run(monkeypatch, errors.Fault("No result."), info)
    [record] = _loud(caplog)
    failure = raised.value.details[0]["health_failure"]
    assert failure["final_attempt"] == 5
    emit = Mock()
    reporter = problems.Reporter("run service", emit)
    reporter.emit(record)
    reporter.emit(record)
    assert emit.call_count == 2
    payload = emit.call_args.args[1]
    assert payload["failure"] == failure
    assert payload["count"] == 1
    assert payload["observation_id"] == failure["failure_id"] == emit.call_args.kwargs["event_id"]
    assert emit.call_args_list[0].kwargs["event_id"] == emit.call_args_list[1].kwargs["event_id"]
    assert problem.interval(payload, datetime.now(UTC), "worker") is not None


async def test_only_a_new_execution_gets_a_new_failure_id(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ApplicationError) as first:
        await _run(monkeypatch, errors.SettingError("No key."), _info())
    with pytest.raises(ApplicationError) as repeated:
        await _run(monkeypatch, errors.SettingError("Still no key."), _info(attempt=2))
    changed = _info()
    changed.workflow_run_id = "after-restart"
    with pytest.raises(ApplicationError) as restarted:
        await _run(monkeypatch, errors.SettingError("No key."), changed)
    original = first.value.details[0]["health_failure"]
    assert repeated.value.details[0]["health_failure"]["failure_id"] == original["failure_id"]
    assert restarted.value.details[0]["health_failure"]["failure_id"] != original["failure_id"]
    assert restarted.value.details[0]["health_failure"]["scoped_key"] == original["scoped_key"]


async def test_a_person_s_refusal_that_stops_an_activity_keeps_its_mark_and_is_not_reported(monkeypatch, caplog):
    err = errors.YoursToFix("The goal names no repo.")
    with pytest.raises(ApplicationError) as raised:
        await _run(monkeypatch, err, _info(attempt=1, most=5))
    assert raised.value.__cause__ is err
    [record] = _loud(caplog)
    assert record.levelno == logging.ERROR and TASK in record.getMessage()
    assert not hasattr(record, "problem")
    assert not raised.value.details
    assert problems.mark(record) == problems.PERSON
    assert problems.reportable(record) is False


async def test_a_retried_family_error_is_a_warning_and_a_code_mistake_at_the_end_is_a_defect(monkeypatch, caplog):
    with pytest.raises(ApplicationError):
        await _run(monkeypatch, errors.OutsideError("GitHub did not answer."), _info(attempt=1, most=3))
    with pytest.raises(KeyError):
        await _run(monkeypatch, KeyError("plan"), _info(attempt=3, most=3))
    warning, error = _loud(caplog)
    assert warning.levelno == logging.WARNING and problems.reportable(warning) is False
    assert error.levelno == logging.ERROR and problems.mark(error) == "defect"


async def test_a_non_retryable_failure_on_its_first_try_is_an_error(monkeypatch, caplog):
    err = ApplicationError("no such repo", type="HarnessConfigError", non_retryable=True)
    with pytest.raises(ApplicationError) as raised:
        await _run(monkeypatch, err, _info(attempt=1, most=5))
    assert raised.value is err
    policy = RetryPolicy(maximum_attempts=5, non_retryable_error_types=["HarnessConfigError"])
    with pytest.raises(ApplicationError):
        await _run(monkeypatch, ApplicationError("again", type="HarnessConfigError"), _info(policy=policy))
    records = _loud(caplog)
    assert [r.levelno for r in records] == [logging.ERROR, logging.ERROR]
    assert all(problems.reportable(r) for r in records)


@pytest.mark.parametrize("err", [asyncio.CancelledError(), CancelledError("Cancelled")])
async def test_a_cancelled_activity_logs_no_failure(monkeypatch, caplog, err):
    with pytest.raises(type(err)) as raised:
        await _run(monkeypatch, err, _info())
    assert raised.value is err
    assert _loud(caplog) == []


def _sdk_record(name: str, msg: str) -> logging.LogRecord:
    return logging.LogRecord(name, logging.WARNING, "_activity.py", 518, msg, (), None)


def test_the_sdk_s_line_for_a_failed_activity_is_not_reported_and_its_other_lines_are():
    said_again = "Completing activity as failed ({'activity_id': '1', 'workflow_id': '" + TASK + "'})"
    assert problems.reportable(_sdk_record("temporalio.activity", said_again)) is False
    assert problems.reportable(_sdk_record("temporalio.activity", "Activity heartbeat failed")) is True
    assert problems.reportable(_sdk_record("temporalio.worker", "Completing activity as failed")) is True
