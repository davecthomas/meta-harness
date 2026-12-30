# Created by Muxxy in run t-bf0b575da01a:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""How a service's client calls one of its routes for a spoken conversation, as the person who is speaking.

Each service's own client (planner, tasks, scheduler, events) has `spoken()` and `call()`, built on this. A call sends
the two headers the edge sends for a signed-in user, `X-MH-Actor` and `X-MH-Role`, taken from the `Work` it is given
and never from the work in effect. It sends no `X-MH-For` header. So the route meets the row rules, the sysadmin
checks and the refusals a console call meets.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from meta_harness import errors, remote

if TYPE_CHECKING:
    from meta_harness.work import Work

SPOKEN_PATH = "/v1/spoken"


class NamesNobody(errors.Fault):
    """A spoken call was made for work that names no person. With the service key alone a service reads every user's
    rows, so the call is refused before anything is sent."""

    def __init__(self) -> None:
        super().__init__("A spoken call needs the person it is for, and this work names nobody.")


def headers(work: Work) -> dict[str, str]:
    """The headers of a call made for the person this work is for.

    Raises:
        NamesNobody: The work names no person.
    """
    if not work.for_user or not work.role:
        raise NamesNobody
    return {"X-MH-Actor": work.for_user, "X-MH-Role": work.role}


def call(
    http: remote.SyncRemote, work: Work, method: str, path: str, query: dict[str, Any] | None, body: Any = None
) -> Any:
    """One route's answer, called as the person the work is for.

    Raises:
        NamesNobody: The work names no person. Nothing is sent.
        remote.Unreachable: No answer came.
        remote.Refused: The route refused the call, with its reason.
    """
    sent = headers(work)
    options: dict[str, Any] = {"headers": sent, "params": query or None}
    if body is not None:
        options["json"] = body
    return http.call(method, path, **options)


def spoken(http: remote.SyncRemote) -> dict[str, Any]:
    """The service's spoken entries: `{hash, entries}`."""
    return http.call("GET", SPOKEN_PATH)
