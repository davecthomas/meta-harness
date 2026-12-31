"""The activity edge's translator for the one error family (meta_harness.errors), and its report of each failure.

An error of the family that leaves an activity becomes the ApplicationError its kind says: its text, the type
recorded histories and retry policies know it by, and no retry for a kind that a retry cannot help.

Each failed attempt is logged once here, naming the activity, the task (the workflow id) and the cause. The Temporal
SDK logs every failed attempt too, as "Completing activity as failed", with no activity, task or cause, so System
health saw every failure of every activity as one problem (VL-15523); problems.py no longer reports that record. An
attempt the SDK tries again is a warning in words problems.RETRY knows as a retry, which System health leaves alone.
A final failure is an error, marked by the error it carries: a family error by its kind alone, so a person's refusal
stays theirs.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import asdict
from typing import Any

from temporalio import activity
from temporalio.api.failure.v1 import Failure
from temporalio.converter import DefaultFailureConverter, PayloadConverter
from temporalio.exceptions import ApplicationError, CancelledError
from temporalio.worker import ActivityInboundInterceptor, ExecuteActivityInput, Interceptor

from meta_harness import errors, problems
from meta_harness.run_service import health_failure, workflows

log = logging.getLogger("meta_harness.run_service")

# Why a final failure is not tried again, as its line says.
NOT_RETRIED = "a retry cannot help this error"
NO_TRIES_LEFT = "it used every try"


def as_activity(err: errors.MuxxyError, failure: dict[str, Any] | None = None) -> ApplicationError:
    """The failure an activity ends with for an error of the family: its text, its type as histories know it, the
    facts the task's stop keeps (workflows._error_facts), and no retry for a kind that a retry cannot help."""
    err = errors.deciding(err)  # type: ignore[assignment]
    facts = {**err.facts, "health_failure": failure} if failure else err.facts
    details = [facts] if facts else []
    return ApplicationError(str(err), *details, type=err.code(), non_retryable=err.retried is False)


def _failure(leaving: BaseException, info: activity.Info) -> tuple[str, bool]:
    """Use the same error code for task links and retry decisions that Temporal sends to the workflow."""
    failure = Failure()
    DefaultFailureConverter().to_failure(leaving, PayloadConverter.default, failure)
    sent = failure.application_failure_info
    policy = info.retry_policy
    never = sent.non_retryable or bool(policy and sent.type and sent.type in (policy.non_retryable_error_types or ()))
    return sent.type or health_failure.UNKNOWN, never


def _report(err: Exception, leaving: BaseException, info: activity.Info) -> dict[str, Any] | None:
    """Log one failed attempt of `err`, which leaves the activity as `leaving`: a warning when the SDK tries it
    again, an error when it was the last."""
    most = info.retry_policy.maximum_attempts if info.retry_policy else 0
    tries = f"{info.attempt} of {most}" if most > 0 else str(info.attempt)
    task = info.workflow_id or "no workflow"
    cause, never = _failure(leaving, info)
    if never:
        reason = NOT_RETRIED
    elif most > 0 and info.attempt >= most:
        reason = NO_TRIES_LEFT
    else:
        log.warning(
            "Activity %s for %s failed on try %s and will retry: %s: %s",
            info.activity_type, task, tries, type(err).__name__, err,
            extra={"problem": "work"},
        )  # fmt: skip
        return None
    failure = None
    if info.workflow_run_id and info.activity_id and not isinstance(errors.deciding(err), errors.YoursToFix):
        link = health_failure.Failure.of(info.workflow_run_id, info.activity_id, info.activity_type, cause)
        failure = {**asdict(link), "final_attempt": info.attempt}
    args = info.activity_type, task, tries, reason
    if isinstance(err, errors.MuxxyError):
        # No mark of its own: the family's error it carries marks it (errors.problem_of), so a person's refusal
        # stays theirs and never reaches System health.
        log.error(
            "Activity %s for %s stopped on try %s, since %s: %s: %s",
            *args,
            type(err).__name__,
            err,
            extra={"health_failure": failure},
        )
        return failure
    # RunTask reports the same failure ID, so its later report cannot correct the first mark.
    kind = workflows.ERROR_KINDS.get(cause, workflows.UNKNOWN_ERROR)
    if failure and (problems.cause(err) == problems.OUTSIDE or kind == "run_system_down"):
        log.error(
            "Activity %s for %s stopped on try %s because a system failed (%s): %s: %s",
            *args,
            type(err).__name__,
            err,
            extra={"problem": "outside", "health_failure": failure},
        )
    elif failure and kind == workflows.UNKNOWN_ERROR:
        log.error(
            "Activity %s for %s crashed on try %s and stops, since %s: %s: %s",
            *args,
            type(err).__name__,
            err,
            extra={"problem": "defect", "health_failure": failure},
        )
    else:
        log.error(
            "Activity %s for %s failed on try %s and stops, since %s: %s: %s",
            *args,
            type(err).__name__,
            err,
            extra={"problem": "work", "health_failure": failure},
        )
    return failure


class _Inbound(ActivityInboundInterceptor):
    async def execute_activity(self, input: ExecuteActivityInput) -> Any:
        try:
            return await super().execute_activity(input)
        except (asyncio.CancelledError, CancelledError):
            raise
        except errors.MuxxyError as err:
            leaving = as_activity(err)
            if failure := _report(err, leaving, activity.info()):
                leaving = as_activity(err, failure)
            raise leaving from err
        except Exception as err:
            _report(err, err, activity.info())
            raise


class ErrorsInterceptor(Interceptor):
    """The activity edge's translator: an error of the family leaves an activity as its ApplicationError, and each
    failed attempt is logged once with its activity, task and cause."""

    def intercept_activity(self, next: ActivityInboundInterceptor) -> ActivityInboundInterceptor:
        return _Inbound(next)
