"""The activity edge's translator for the one error family (meta_harness.errors), and its report of each failure.

An error of the family that leaves an activity becomes the ApplicationError its kind says: its text, the type
recorded histories and retry policies know it by, and no retry for a kind that a retry cannot help.

Each failed attempt is logged once here, naming the activity, the task (the workflow id) and the cause. The Temporal
SDK logs every failed attempt too, as "Completing activity as failed", with no activity, task or cause, so System
health saw every failure of every activity as one problem (VL-15523); problems.py no longer reports that record. An
attempt the SDK tries again is a warning in words problems.RETRY knows as a retry, which System health leaves alone.
A final failure is an error, marked by the error it carries.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from temporalio import activity
from temporalio.exceptions import ApplicationError, CancelledError
from temporalio.worker import ActivityInboundInterceptor, ExecuteActivityInput, Interceptor

from meta_harness import errors

log = logging.getLogger("meta_harness.run_service")

# Why a final failure is not tried again, as its line says.
NOT_RETRIED = "a retry cannot help this error"
NO_TRIES_LEFT = "it used every try"


def as_activity(err: errors.MuxxyError) -> ApplicationError:
    """The failure an activity ends with for an error of the family: its text, its type as histories know it,
    and no retry for a kind that a retry cannot help."""
    err = errors.deciding(err)  # type: ignore[assignment]
    return ApplicationError(str(err), type=err.code(), non_retryable=err.retried is False)


def _never_retried(err: BaseException, info: activity.Info) -> bool:
    """Whether the error itself stops the SDK from trying again: a kind a retry cannot help, an ApplicationError
    marked non-retryable, or a type the retry policy names as one not to retry."""
    if isinstance(err, errors.MuxxyError):
        decided = errors.deciding(err)
        if getattr(decided, "retried", None) is False:
            return True
        kind = decided.code() if isinstance(decided, errors.MuxxyError) else type(decided).__name__
    elif isinstance(err, ApplicationError):
        if err.non_retryable:
            return True
        kind = err.type or type(err).__name__
    else:
        kind = type(err).__name__
    policy = info.retry_policy
    return bool(policy and policy.non_retryable_error_types and kind in policy.non_retryable_error_types)


def _report(err: Exception, info: activity.Info) -> None:
    """Log one failed attempt: a warning when the SDK tries it again, an error when it was the last."""
    most = info.retry_policy.maximum_attempts if info.retry_policy else 0
    tries = f"{info.attempt} of {most}" if most > 0 else str(info.attempt)
    task = info.workflow_id or "no workflow"
    if _never_retried(err, info):
        reason = NOT_RETRIED
    elif most > 0 and info.attempt >= most:
        reason = NO_TRIES_LEFT
    else:
        log.warning(
            "Activity %s for %s failed on try %s and will retry: %s: %s",
            info.activity_type, task, tries, type(err).__name__, err,
            extra={"problem": "work"},
        )  # fmt: skip
        return
    log.error(
        "Activity %s for %s failed on try %s and stops, since %s: %s: %s",
        info.activity_type, task, tries, reason, type(err).__name__, err,
        extra={"problem": "work"},
    )  # fmt: skip


class _Inbound(ActivityInboundInterceptor):
    async def execute_activity(self, input: ExecuteActivityInput) -> Any:
        try:
            return await super().execute_activity(input)
        except (asyncio.CancelledError, CancelledError):
            raise
        except errors.MuxxyError as err:
            _report(err, activity.info())
            raise as_activity(err) from err
        except Exception as err:
            _report(err, activity.info())
            raise


class ErrorsInterceptor(Interceptor):
    """The activity edge's translator: an error of the family leaves an activity as its ApplicationError, and each
    failed attempt is logged once with its activity, task and cause."""

    def intercept_activity(self, next: ActivityInboundInterceptor) -> ActivityInboundInterceptor:
        return _Inbound(next)
