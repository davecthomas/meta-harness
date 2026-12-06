"""Who is calling a service's API (docs/specs/service-classes/11-inbound-api.md).

Every service read its caller in a dependency of its own: the same key lookup, the same refusal of `system`, the
same naming of the request's `Work`, written four times with small differences. `identify` builds that one
dependency. A route depends on it, gets a `Caller`, and from then on runs as the request's `Work`: the console
user the edge names is held to their own goals, and a service's own call reads everything.

A route raises an error of the family (meta_harness/errors.py) and the one translator answers it; `refuse` is
for the few refusals that are about the request itself, such as an unknown key.
"""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from fastapi import Depends, Header, HTTPException

from meta_harness import auth, errors, owners
from meta_harness.work import Work


class UnknownKey(errors.YoursToFix):
    """The request's API key is none this service knows."""

    answers_with = 401


class NotAllowed(errors.YoursToFix):
    """The caller is known and may not do this."""

    answers_with = 403


@dataclass(frozen=True)
class Caller:
    """Who a request is from."""

    # The key's label.
    label: str
    # Whether the key is a control-plane service's, such as the edge's.
    service: bool
    # Who audit events name: the key's label, or for a service key the user it acts for.
    actor: str = ""
    # The signed-in user's role, which the edge sends on everything it forwards and no service does.
    role: str | None = None

    @property
    def admin(self) -> bool:
        """Whether the caller is an admin: a key of the service's own callers is, and the edge names the role of
        who it acts for."""
        return not self.service or self.role == "admin"

    @property
    def from_browser(self) -> bool:
        """Whether the request came from a signed-in user through the edge."""
        return self.service and self.role is not None


def identify(
    services: dict[str, str],
    own: dict[str, str] | None = None,
    *,
    always_a_user: bool = False,
    unknown: str = "unknown API key",
) -> Callable[..., Coroutine[Any, Any, Caller]]:
    """The dependency that reads who is calling and names the request's `Work`.

    services: the control-plane services' keys. own: the keys of the service's own callers (operators, or the
    task service's callers), who act for themselves and read everything. always_a_user: a service key's named
    actor is a console user even with no role, as the planner reads it. unknown: what an unknown key is told.

    It is a coroutine so that the `Work` it names holds for the handler: a plain function would run in a thread
    of its own.
    """

    async def caller(
        key: str = Depends(auth.bearer),
        actor: str | None = Header(default=None, alias="X-MH-Actor"),
        role: str | None = Header(default=None, alias="X-MH-Role"),
        for_user: str | None = Header(default=None, alias=owners.FOR_USER),
        for_admin: str | None = Header(default=None, alias=owners.FOR_ADMIN),
    ) -> Caller:
        if own and (label := auth.label_for(key, own)):
            Work.from_request(None).begin()
            return Caller(label, service=False, actor=label)
        if label := auth.label_for(key, services):
            auth.not_system(actor)
            if always_a_user:
                Work.from_request(actor, role if role is not None else "").begin()
            else:
                auth.not_system(for_user)
                Work.from_request(actor, role, for_user, for_admin).begin()
            return Caller(label, service=True, actor=actor or label, role=role)
        raise UnknownKey(unknown)

    return caller


class Missing(errors.NotThere):
    """What a route was asked for is not there, or is not the caller's to see."""


def found[T](row: T | None, what: str) -> T:
    """The row, or the standard not-found for it: `found(store.find(conn, ref), "task")` answers 404 "no such
    task". A route says what it looked for and nothing about statuses."""
    if row is None:
        raise Missing(f"no such {what}")
    return row


@contextmanager
def reading(what: str, do: str) -> Iterator[None]:
    """A route's read of something another service or system holds. A failure answers 502 "could not read
    <what>: <why>." and then what to do, so no route words that again. The person's own refusal
    and a setting to fix pass through as they are."""
    try:
        yield
    except (errors.YoursToFix, errors.SettingError, HTTPException):
        raise
    except Exception as err:
        raise errors.OutsideError(f"could not read {what}: {err}.", do) from err
