"""Who a piece of work is for, who pays for it and who it acts as (docs/technical-design.md).

Those three facts were five hidden values, each set by its own function in its own module, and work that set none
got a default. A `Work` holds them together, is made in a few named ways, and is the only thing that sets them:
`work.run()` for a block and `work.begin()` for the rest of a request. The code host reads `Work.acts_as`. The other
hidden values stay as the carriers the stores and the model calls still read, until each of those takes a `Work`.

Made by:

- `Work.from_request` in a service's request handling: the signed-in user the edge names, or the user a calling
  service names, or a service's own work. A read about one goal or task, or of the list of every goal, reads
  widely (`reading`, inbound.reads_every_goal), and a sysadmin's such work reads every user's goal (owners.py).
- `Work.for_goal` in a service's own work for one goal: it reads everything, the goal's owner's keys pay, and it
  acts on the code host as the goal's operator.
- `Work.for_task` in an activity, which holds a task's id and no goal.
- `Work.as_user` in a service's own work for one user, such as their report: it reads what they may see.
- `Work.for_deployment` for the deployment's own work, by name: it reads everything, the deployment's keys pay,
  and it acts as the GitHub App.

`current()` is the work in effect, and `paid_by`, `acting`, `seen_by`, `about` and `on` make the next from it where one
fact changes for a step. A workflow carries ids and never a `Work`.
"""

from __future__ import annotations

import contextvars
import dataclasses
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from meta_harness import access_levels, owners, user_keys
from meta_harness import acting as _acting

# Whose GitHub access the running work uses: an operator's login, or "" for the GitHub App. Only a `Work` sets it,
# and the code host reads it as `Work.acts_as`.
_acts_as: contextvars.ContextVar[str] = contextvars.ContextVar("mh_acting_as", default="")
# The goal and the task the running work is about, "" for none. Only a `Work` sets them, and a model call's record
# reads them (spend.record).
_about_goal: contextvars.ContextVar[str] = contextvars.ContextVar("mh_about_goal", default="")
_about_task: contextvars.ContextVar[str] = contextvars.ContextVar("mh_about_task", default="")
# The connected app the running work was asked for through, by the name it gave itself, or "" for none. Only a `Work`
# sets it, and the history reads it (from_app).
_app: contextvars.ContextVar[str] = contextvars.ContextVar("mh_from_app", default="")


def _name(user: str | None) -> str | None:
    return user.strip().lower() if user and user.strip() else None


def _role(user: str | None, role: str) -> str:
    """The role a work for this user holds: one the table names, and none for work that names nobody."""
    return access_levels.role_of(role) if user else ""


@dataclass(frozen=True)
class Work:
    """One piece of work: who it reads as, whose keys pay for its model calls, and who it is on the code host."""

    # The console user whose goals this work may see. None reads everything: a service's own work.
    for_user: str | None = None
    # That user's role (access_levels.ROLES), which decides what else they read and change (access_levels.py). An
    # admin also sees what belongs to no goal. "" for work that names nobody.
    role: str = ""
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
    # Whether the work reads widely: a read about one goal or task, or of the list of every goal
    # (inbound.reads_every_goal). A sysadmin's such work reads every user's goal; any other work, a change and every
    # other list included, reads only what their role reads without it (access_levels.WHILE_READING).
    reading: bool = False
    # The goal and the task the work is about, for the record of the model calls it makes (spend.record). Empty: none,
    # several, or not known. They say nothing of who reads, who pays or who acts.
    goal_id: str = ""
    task_id: str = ""
    # The connected app the person asked through, by the name it gave itself (docs/specs/connect-apps.md). Empty: they
    # asked in Muxxy. It decides who the history says acted, and what an app may not do for its person.
    app: str = ""

    @property
    def is_admin(self) -> bool:
        """Whether the user this work is for is an admin."""
        return self.role == access_levels.ADMIN

    @classmethod
    def from_request(
        cls,
        actor: str | None,
        role: str | None = None,
        for_user: str | None = None,
        for_admin: str | None = None,
        reading: bool = False,
        for_reading: str | None = None,
        for_role: str | None = None,
        app: str = "",
    ) -> Work:
        """A request's work.

        A request with a role is the edge's, for the signed-in user it names (actor, role): the edge sends a role
        on everything it forwards, and no service does. One with no role is a service's. It is for the user that
        service called for (for_user, with for_role, or from a service that sends no role, for_admin) when it names
        one. With no such user, a service acting under its own name (owners.SERVICE_ACTORS) and a request naming
        nobody read everything. Any other actor is held to their own goals. A role the code does not know is a
        user's. The user's keys pay, and the deployment's when there is no user.

        reading: the request reads widely (inbound.reads_every_goal). A service's request for a user reads so only
        when the user's own request did too (for_reading), so a change never reads more through the service it
        calls.

        app: the connected app the edge says the person asked through."""
        named_actor = bool(actor and actor.strip())
        if named_actor and role is not None:
            user, said = _name(actor), access_levels.role_of(role)
        elif for_user and for_user.strip():
            fallback = access_levels.ADMIN if for_admin == "1" else access_levels.USER
            user, said = _name(for_user), access_levels.role_of(for_role) if for_role else fallback
            reading = reading and for_reading == "1"
        elif named_actor and not owners.is_service_actor(actor):
            user, said = _name(actor), access_levels.USER
        else:
            user, said = None, ""
        return cls(for_user=user, role=said, payer=user, payer_named=False, reading=bool(user) and reading, app=app)

    @classmethod
    def for_goal(cls, goal: dict[str, Any]) -> Work:
        """A service's own work for one goal."""
        return cls(
            payer=owners.owner_of(goal) or None,
            acts_as=_acting.of(goal),
            repo=goal_repo(goal),
            goal_id=str(goal.get("id") or ""),
        )

    @classmethod
    def for_task(cls, task_id: str | None, goal_id: str | None = None) -> Work:
        """An activity's work for the task or the goal its request names. Reads the database."""
        acts_as = _acting.of_goal(goal_id) if goal_id else _acting.of_task(task_id)
        # The run service asks the planner who pays for a task where it makes a model call (activities._who_pays),
        # so an activity's work names no payer until then, and a call it forgot to name one for is refused.
        return cls(acts_as=acts_as, named=False, payer_named=False, goal_id=str(goal_id or ""), task_id=task_id or "")

    @classmethod
    def as_user(cls, user: str | None, role: str = access_levels.USER, admin: bool = False) -> Work:
        """A service's own work for one user, in their role: it reads what they may see, and their keys pay. admin:
        the user is an admin, as callers from before the role say it."""
        found = _name(user)
        return cls(
            for_user=found, role=_role(found, access_levels.ADMIN if admin else role), payer=found, payer_named=False
        )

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

    def on(self, goal_id: str | None = None, task_id: str | None = None) -> Work:
        """This work about one goal, one task, or a task of a goal. Empty or None: none."""
        return dataclasses.replace(self, goal_id=str(goal_id or ""), task_id=str(task_id or ""))

    def through(self, app: str | None) -> Work:
        """This work asked for through a connected app. Empty or None: in Muxxy."""
        return dataclasses.replace(self, app=app or "")

    def seen_by(self, user: str | None, role: str = access_levels.USER) -> Work:
        """This work reading as another user, in their role. None: everything."""
        found = _name(user)
        return dataclasses.replace(self, for_user=found, role=_role(found, role), named=True)

    def _set(self) -> list[tuple[Any, Any]]:
        return [
            (owners._asking, owners._asking.set(self.for_user)),
            (owners._role, owners._role.set(self.role)),
            (owners._named, owners._named.set(self.named)),
            (owners._reading, owners._reading.set(self.reading)),
            (user_keys._payer, user_keys._payer.set(self.payer if self.payer_named else user_keys.UNNAMED)),
            (_acts_as, _acts_as.set(self.acts_as)),
            (user_keys._repo, user_keys._repo.set(self.repo)),
            (_about_goal, _about_goal.set(self.goal_id)),
            (_about_task, _about_task.set(self.task_id)),
            (_app, _app.set(self.app)),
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
        role=owners.asking_role(),
        payer=user_keys.payer(),
        acts_as=_acts_as.get(),
        named=owners.named(),
        payer_named=payer_named,
        repo=user_keys._repo.get(),
        reading=owners.reading(),
        goal_id=_about_goal.get(),
        task_id=_about_task.get(),
        app=_app.get(),
    )


def from_app(actor: str | None) -> str:
    """The connected app through which `actor` did what the running work records, or "" when they did it in Muxxy.
    What a service does under its own name in the same work, such as the planner naming a new goal, is no app's."""
    return _app.get() if actor and not owners.is_service_actor(actor) else ""
