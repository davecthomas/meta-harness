"""The one family every error in Muxxy belongs to (docs/technical-design.md).

An error is one of four kinds, by who can fix it: the person who asked, an admin's setting, another system, or
Muxxy. A feature's own error class derives from a kind, and the kind decides the rest the same way everywhere: the
status an API answers with, whether an activity's failure is retried, and how a log line that carries the error is
marked for Muxxy Health. No route, activity or log call decides those again.

`answer` is the API edge's translator (said.install_scrubber installs it on every service). The activity edge's
is run_service/errors_interceptor.py. This module imports nothing heavy: every service and the workflow's own
imports reach it.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, ClassVar, TypeVar, cast

if TYPE_CHECKING:
    from starlette.requests import HTTPConnection
    from fastapi.responses import JSONResponse

_log = logging.getLogger(__name__)

YOURS = "yours"
SETTING = "setting"
OUTSIDE = "outside"
FAULT = "fault"
# What an error raised with no text answers with.
NO_TEXT = "Muxxy could not do that. Try again, and tell a sysadmin if it happens twice."


class MuxxyError(Exception):
    """An error a person may read: what happened, then what to do. Raise a kind below, or a subclass of one."""

    kind: ClassVar[str] = FAULT
    # The status an API answers with when this error reaches the edge.
    answers_with: ClassVar[int] = 500
    # How a log line carrying this error is marked for Muxxy Health (problems.MARKS), or None for no mark.
    marks: ClassVar[str | None] = "defect"
    # Whether an activity that ends with this error is tried again. None leaves it to the activity's policy.
    retried: ClassVar[bool | None] = None
    # The type an activity's failure carries. Recorded histories and retry policies read it, so a class that
    # had one keeps it. Defaults to the class's name, as Temporal does for any exception.
    activity_type: ClassVar[str | None] = None
    # Whether an API answers with the error's `reasons` as a list, in place of its text.
    lists_reasons: ClassVar[bool] = False
    # The Advanced setting the error names, by its key, such as a daily cap that was reached: the console links its
    # field beside the error for a sysadmin (`/config?kind=advanced&field=<key>`). None for an error that names none.
    fix_field: str | None = None

    def __init__(self, what: object = "", do: str = "", *rest: Any) -> None:
        text = f"{what} {do}".strip() if do else str(what)
        super().__init__(text, *rest)
        self.what = str(what)
        self.do = do

    def __str__(self) -> str:
        return str(self.args[0]) if self.args else ""

    def answer_headers(self) -> dict[str, str]:
        """Headers an API's answer carries for this error, such as when to ask again."""
        return {}

    def answers(self) -> int:
        """The status an API answers with for this error. Its kind's, unless one class covers two cases and the
        error itself knows which it is: a tracker's refusal against a tracker that did not answer."""
        return self.answers_with

    @property
    def facts(self) -> dict[str, Any]:
        """What code reads of this error beside its name, as plain data. A task that the error stops keeps it."""
        return {}

    @classmethod
    def code(cls) -> str:
        """The error's name for code to read: a caller's branch, an activity failure's type. Never text for a
        person."""
        return cls.activity_type or cls.__name__


class YoursToFix(MuxxyError):
    """What the person asked for cannot be done as asked: they change the request."""

    kind = YOURS
    answers_with = 422
    # A person's request Muxxy refused, and told them why: never a problem of Muxxy's (problems.PERSON).
    marks = "person"
    retried = False


class NotThere(YoursToFix):
    """What the person named does not exist, or is not theirs to see."""

    answers_with = 404


class NotNow(YoursToFix):
    """What the person asked for is refused in the state things are in."""

    answers_with = 409


class SettingError(MuxxyError):
    """A setting, a key or a connection is missing or wrong: an admin or the user fixes it in Settings."""

    kind = SETTING
    answers_with = 409
    marks = "setup"
    retried = False
    # Where the setting is fixed, for Muxxy Health's button (problems.FIX_AT): config:<name>, users, github_app,
    # environment:<NAME> or a link.
    # None when the error's text says where. A class sets it, or an error for one setting sets its own.
    fix_at: str | None = None


class OutsideError(MuxxyError):
    """Another system failed or refused: a model provider, the code host, a tracker, a sibling service."""

    kind = OUTSIDE
    answers_with = 502
    # Another system failed: Muxxy's own defect only while it goes on past the sysadmin's lines (health/rules.py).
    marks = "outside"


class Fault(MuxxyError):
    """Muxxy itself is wrong: a state its code should not reach."""


def body(err: MuxxyError, detail: str) -> dict[str, Any]:
    """What an API answers for an error. `detail` stays the text a caller reads, as before this family, so old
    and new code read the same body while a deploy runs both. An error that names where it is fixed adds `fix_at`
    (a setting error's place) and `fix_field` (an Advanced setting's key), which the console's ErrorAlert links
    for a sysadmin. A start refused because the task changed adds `next`, the steps it has now
    (stop_steps/checked.py NotOffered)."""
    if err.lists_reasons:
        # A refusal that lists its reasons (inbound.Refused) answers with the list, as such a refusal always has.
        reasons = [str(reason) for reason in getattr(err, "reasons", [])]
        found: dict[str, Any] = {"detail": {"reasons": reasons}, "kind": err.kind, "error": err.code()}
    else:
        found = {"detail": detail, "kind": err.kind, "error": err.code()}
    place, field = getattr(err, "fix_at", None), getattr(err, "fix_field", None)
    if place:
        found["fix_at"] = place
    if field:
        found["fix_field"] = field
    if (steps := getattr(err, "next", None)) is not None:
        found["next"] = steps
    return found


Under = TypeVar("Under", bound=MuxxyError)


def _under(err: BaseException, kind: type[Under]) -> Under | None:
    """The first error of a kind this one was raised from (`raise ... from err`), or None. A person's refused request
    says more than anything under it, so the search ends there."""
    found = err.__cause__
    for _ in range(10):
        if found is None or isinstance(found, YoursToFix):
            break
        if isinstance(found, kind):
            return found
        found = found.__cause__
    return None


def deciding(err: BaseException) -> BaseException:
    """The error that says what a failure means: a setting error a handler wrapped as an outage or a fault (`raise
    ... from err`), else the error itself. A missing setting is what failed, however a handler on its way up wrapped
    it: wrapped, it would show as an outage and tell the person to try again, which fails the same way. A person's
    refused request says more than anything under it, and stays as it is."""
    if isinstance(err, (YoursToFix, SettingError)):
        return err
    return _under(err, SettingError) or err


def meaning(err: MuxxyError) -> MuxxyError:
    """The error whose kind a failure has: the one that decides it (`deciding`), or the fault of Muxxy's own that a
    feature wrapped as an outage, such as a request no model's answer satisfied (ai.UnusableAnswer). Read as an outage,
    a fault in Muxxy would wait for another system to come back. The feature's own error still says it: what was not
    done, and what to do."""
    found = cast(MuxxyError, deciding(err))
    return (_under(found, Fault) or found) if isinstance(found, OutsideError) else found


def told(err: MuxxyError, method: str, path: str) -> tuple[MuxxyError, str]:
    """Logs an error of the family that reached a caller, once, at its kind's level, and returns the error whose kind
    it has (`meaning`) with its text as the caller reads it: the internals taken out. method, path: the request it
    answers. A WebSocket that ends on an error tells its caller the same way, as "WS"."""
    from meta_harness import said

    says, means = deciding(err), meaning(err)
    text = str(says)
    level = logging.ERROR if means.kind == FAULT else logging.WARNING
    _log.log(level, "%s %s answered %s: %s", method, path, means.answers(), text, exc_info=says)
    return means, (said.scrub_detail(text) if text else NO_TEXT)


async def answer(request: HTTPConnection, err: Exception) -> JSONResponse:
    """The API edge's translator: an error of the family that reached the edge answers with its kind's status
    and its text with the internals taken out. A WebSocket's handshake is answered the same way, as "WS"."""
    from fastapi.responses import JSONResponse

    assert isinstance(err, MuxxyError)
    err, text = told(err, request.scope.get("method") or "WS", request.url.path)
    return JSONResponse(body(err, text), status_code=err.answers(), headers=err.answer_headers() or None)


def carried(record: logging.LogRecord) -> MuxxyError | None:
    """The family's error a log record carries, as its exception or as one of its values: the one whose kind the
    failure has (`meaning`)."""
    found = record.exc_info[1] if isinstance(record.exc_info, tuple) else None
    if not isinstance(found, MuxxyError):
        args = record.args if isinstance(record.args, tuple) else ()
        found = next((a for a in args if isinstance(a, MuxxyError)), None)
    return meaning(found) if found is not None else None


def problem_of(record: logging.LogRecord) -> str | None:
    """The kind Muxxy Health gives a log record from the family's error it carries, or None when it carries none."""
    found = carried(record)
    return found.marks if found is not None else None
