"""The activity edge's translator for the one error family (meta_harness.errors).

An error of the family that leaves an activity becomes the ApplicationError its kind says: its text, the type
recorded histories and retry policies know it by, and no retry for a kind that a retry cannot help.
"""

from __future__ import annotations

from typing import Any

from temporalio.exceptions import ApplicationError
from temporalio.worker import ActivityInboundInterceptor, ExecuteActivityInput, Interceptor

from meta_harness import errors


def as_activity(err: errors.MuxxyError) -> ApplicationError:
    """The failure an activity ends with for an error of the family: its text, its type as histories know it,
    and no retry for a kind that a retry cannot help."""
    err = errors.deciding(err)  # type: ignore[assignment]
    return ApplicationError(str(err), type=err.code(), non_retryable=err.retried is False)


class _Inbound(ActivityInboundInterceptor):
    async def execute_activity(self, input: ExecuteActivityInput) -> Any:
        try:
            return await super().execute_activity(input)
        except errors.MuxxyError as err:
            raise as_activity(err) from err


class ErrorsInterceptor(Interceptor):
    """The activity edge's translator: an error of the family leaves an activity as its ApplicationError."""

    def intercept_activity(self, next: ActivityInboundInterceptor) -> ActivityInboundInterceptor:
        return _Inbound(next)
