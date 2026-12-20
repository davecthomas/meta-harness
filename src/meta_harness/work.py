"""Who a piece of work is for, who pays for it and who it acts as (docs/technical-design.md).

Those three facts were five hidden values, each set by its own function in its own module, and work that set none
got a default. A `Work` holds them together, is made in a few named ways, and is the only thing that sets them:
`work.run()` for a block and `work.begin()` for the rest of a request. The code host reads `Work.acts_as`. The other
hidden values stay as the carriers the stores and the model calls still read, until each of those takes a `Work`.

Made by:

- `Work.from_request` in a service's request handling: the signed-in user the edge names, or the user a calling
  service names, or a service's own work. A request whose method changes nothing only reads (`reading`), and a
  sysadmin's reading work reads every goal (owners.may_see).
- `Work.for_goal` in a service's own work for one goal: it reads everything, the goal's owner's keys pay, and it
  acts on the code host as the goal's operator.
- `Work.for_task` in an activity, which holds a task's id and no goal.
- `Work.as_user` in a service's own work for one user, such as their report: it reads what they may see.
- `Work.for_deployment` for the deployment's own work, by name: it reads everything, the deployment's keys pay,
  and it acts as the GitHub App.

`current()` is the work in effect, and `paid_by`, `acting`, `seen_by` and `own` make the next from it where one
fact changes for a step. A workflow carries ids and never a `Work`.
"""

from __future__ import annotations

import contextvars
import dataclasses
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from meta_harness import acting as _acting
from meta_harness import owners, user_keys

# Whose GitHub access the running work uses: an operator's login, or "" for the GitHub App. Only a `Work` sets it,
# and the code host reads it as `Work.acts_as`.
_acts_as: contextvars.ContextVar[str] = contextvars.ContextVar("mh_acting_as", default="")


def _name(user: str | None) -> str | None:
    return user.strip().lower() if user and user.strip() else None


@dataclass(frozen=True)
class Work:
    """One piece of work: who it reads as, whose keys pay for its model calls, and who it is on the code host."""

    # The console user whose goals this work may see. None reads everything: a service's own work.
    for_user: str | None = None
    # Whether that user is an admin, who also sees what belongs to no goal and a sysadmin's goals.
    is_admin: bool = False
    # Whose keys pay for a model call. None: the deployment's.
    payer: str | None = None
    # The operator this work is on the code host. Empty: the GitHub App.
    acts_as: str = ""
    # What the deployment's own work is, for a log line or a refusal to name.
    reason: str = ""
    # Whether the work said who it is for, and who pays. Work that said neither is told apart by these.
    named: bool = True
    payer_named: bool = True
    # The repo the work is about, which its model calls name to the gateway for its cost and log records (with the
    # payer as the user: user_keys.stamp). Empty: none, or several.
    repo: str = ""
    # Whether the work only reads: a request whose method changes nothing. A sysadmin's reading work reads every
    # goal; any other work is held to the goals its user may change (owners.may_change).
    reading: bool = False

    @classmethod
    def from_request(
        cls,
        actor: str | None,
        role: str | None = None,
        for_user: str | None = None,
        for_admin: str | None = None,
        reading: bool = False,
        for_reading: str | None = None,
    ) -> Work:
        """A request's work.

        A request with a role is the edge's, for the signed-in user it names (actor, role): the edge sends a role
        on everything it forwards, and no service does. One with no role is a service's. It is for the user that
        service called for (for_user, for_admin) when it names one. With no such user, a service acting under its
        own name (owners.SERVICE_ACTORS) and a request naming nobody read everything. Any other actor is held to
        their own goals. The user's keys pay, and the deployment's when there is no user.

        reading: the request's method changes nothing. A service's request for a user only reads when the user's
        own request did too (for_reading), so a change never reads more through the service it calls."""
        named_actor = bool(actor and actor.strip())
        if named_actor and role is not None:
            user, admin = _name(actor), role == "admin"
        elif for_user and for_user.strip():
            user, admin = _name(for_user), for_admin == "1"
            reading = reading and for_reading == "1"
        elif named_actor and not owners.is_service_actor(actor):
            user, admin = _name(actor), False
        else:
            user, admin = None, False
        return cls(for_user=user, is_admin=admin, payer=user, payer_named=False, reading=bool(user) and reading)

    @classmethod
    def for_goal(cls, goal: dict[str, Any]) -> Work:
        """A service's own work for one goal."""
        return cls(payer=owners.owner_of(goal) or None, acts_as=str(goal.get("acts_as") or ""), repo=goal_repo(goal))

    @classmethod
    def for_task(cls, task_id: str | None, goal_id: str | None = None) -> Work:
        """An activity's work for the task or the goal its request names. Reads the database."""
        acts_as = _acting.of_goal(goal_id) if goal_id else _acting.of_task(task_id)
        # The run service asks the planner who pays for a task where it makes a model call (activities._who_pays),
        # so an activity's work names no payer until then, and a call it forgot to name one for is refused.
        return cls(acts_as=acts_as, named=False, payer_named=False)

    @classmethod
    def as_user(cls, user: str | None, admin: bool = False) -> Work:
        """A service's own work for one user: it reads what they may see, and their keys pay."""
        return cls(for_user=_name(user), is_admin=admin, payer=_name(user), payer_named=False)

    @classmethod
    def for_deployment(cls, reason: str) -> Work:
        """The deployment's own work, by name."""
        return cls(reason=reason)

    def paid_by(self, user: str | None) -> Work:
        """This work with another payer. None: the deployment's keys."""
        return dataclasses.replace(self, payer=_name(user), payer_named=True)

    def acting(self, identity: str | None) -> Work:
        """This work as another operator on the code host. Empty or None: the GitHub App."""
        return dataclasses.replace(self, acts_as=identity or "")

    def about(self, repo: str | None) -> Work:
        """This work about one repo, such as a task's. Empty or None: none."""
        return dataclasses.replace(self, repo=repo or "")

    def seen_by(self, user: str | None, admin: bool = False) -> Work:
        """This work reading as another user. None: everything."""
        return dataclasses.replace(self, for_user=_name(user), is_admin=admin, named=True)

    def own(self) -> Work:
        """This work held to the goals its user may change, as a change is, though it only reads: for what asks a
        person to act, and for their own Overview, which is written on their keys."""
        return dataclasses.replace(self, reading=False)

    def _set(self) -> list[tuple[Any, Any]]:
        return [
            (owners._asking, owners._asking.set(self.for_user)),
            (owners._admin, owners._admin.set(self.is_admin)),
            (owners._named, owners._named.set(self.named)),
            (owners._reading, owners._reading.set(self.reading)),
            (user_keys._payer, user_keys._payer.set(self.payer if self.payer_named else user_keys.UNNAMED)),
            (_acts_as, _acts_as.set(self.acts_as)),
            (user_keys._repo, user_keys._repo.set(self.repo)),
        ]

    def begin(self) -> None:
        """From here on, the running request or loop turn is this work. For a request's own handling, where no
        block spans the handler. Everything else uses `run`."""
        self._set()

    @contextmanager
    def run(self) -> Iterator[Work]:
        """Inside the block, the running code is this work."""
        tokens = self._set()
        try:
            yield self
        finally:
            for carrier, token in reversed(tokens):
                carrier.reset(token)


def goal_repo(goal: dict[str, Any]) -> str:
    """The repo a goal's own work is about: its only repo, or empty when it has several or none."""
    repos = {str(r) for r in goal.get("repos") or [] if r}
    return repos.pop() if len(repos) == 1 else ""


def current() -> Work:
    """The work in effect now. Work that never said who it is for reads with `named` false."""
    payer_named = user_keys._payer.get() is not user_keys.UNNAMED
    return Work(
        for_user=owners.asking(),
        is_admin=owners.asking_admin(),
        payer=user_keys.payer(),
        acts_as=_acts_as.get(),
        named=owners.named(),
        payer_named=payer_named,
        repo=user_keys._repo.get(),
        reading=owners.reading(),
    )
