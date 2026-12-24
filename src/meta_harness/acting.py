"""Whose GitHub access a piece of work uses: the goal's operator's own connection, or the GitHub App.

A goal an operator creates after connecting GitHub acts as them (`planner.goal.acts_as`). Work for that goal
says so in its `Work.acts_as`, and the code host (code_hosts/github.py) then uses the operator's token in place of
an App installation's. Nothing named: the App.

What a goal records is not always what it uses. `of` is the one rule that decides, and every reader of a goal's
`acts_as` asks it (tests/test_acts_as_readers.py):

- On Muxxy's own repo a goal acts as its owner only when its owner is a sysadmin. Everyone else's goal there acts as
  the App, so a Muxxy dev needs no access of their own on GitHub and their token is never read.
- Nobody but a sysadmin acts under a sysadmin's name. A goal someone else owns never uses a sysadmin's connection.

`for_repo` holds the first rule again at each call to GitHub, for work that names a person and not a goal, such as a
page a Muxxy dev reads.

One call goes by neither: the merge of a change to Muxxy's own repo that a sysadmin approved is made as that sysadmin
(`for_approved_merge`, run_service/merge_as.py).

The token is read from the planner's store each time it is needed, never kept here, never logged and never put
in an event.
"""

from __future__ import annotations

import inspect
import time
from collections.abc import Callable, Sequence
from typing import Any

import httpx
from psycopg.rows import dict_row

from meta_harness import access_levels, db, github_app, github_user
from meta_harness import errors

# How long a goal's operator is remembered, so a loop over many tasks does not ask the database for each.
HELD_SECONDS = 30.0
_held: dict[str, tuple[float, str]] = {}


class ActingError(errors.OutsideError, RuntimeError):
    """GitHub could not be used as the operator. The message says what to do."""

    def __init__(self, message: str, retryable: bool = False, status: int | None = None) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.status = status


def stored(goal: dict[str, Any]) -> str:
    """The person a goal records that it acts as, for saying what a change of it changed. Whose access the goal uses
    is `of`."""
    return str(goal.get("acts_as") or "").strip()


def _same(one: str, other: str) -> bool:
    return one.strip().lower() == other.strip().lower()


def _role(identity: str) -> str:
    """The role this person holds now (users.role_of). Read each time, so a role taken away ends what it gave."""
    from meta_harness.planner import users

    with db.session(autocommit=True) as conn:
        return users.role_of(conn, identity)


def of(goal: dict[str, Any]) -> str:
    """Whose GitHub connection the goal uses; "" for the GitHub App. The one read rule (the module says what it
    holds). goal: its acts_as, its owner or created_by, and its repos. Reads the database for a goal on Muxxy's own
    repo, and for one that records someone other than its owner."""
    from meta_harness import owners
    from meta_harness.planner import muxxy_devs

    who = stored(goal)
    if not who:
        return ""
    owner = owners.owner_of(goal)
    theirs = _same(who, owner)
    # A row read without its repos cannot say it is off Muxxy's own repo: a KeyError is a caller to fix.
    if muxxy_devs.on_muxxy(goal["repos"]):
        return who if theirs and _role(who) == access_levels.ADMIN else ""
    if theirs or not owner or owners.is_system(owner) or _role(who) != access_levels.ADMIN:
        return who
    # A sysadmin's connection on another person's goal. It uses its owner's, which asks them to connect when they
    # have none, and never the App in place of a person.
    return owner


def for_repo(identity: str, repo: str) -> str:
    """Whose GitHub connection a call about this repo uses, for work that acts as this person; "" for the GitHub App.
    A Muxxy dev's work on Muxxy's own repo uses the App whatever started it. Reads the database for Muxxy's own repo
    alone."""
    from meta_harness.planner import muxxy_devs

    if not identity or not muxxy_devs.on_muxxy([repo]):
        return identity
    return "" if _role(identity) == access_levels.MUXXY_DEV else identity


def for_approved_merge(who: str) -> str:
    """The GitHub connection of the sysadmin who approved a change to Muxxy's own repo, for the one call that merges
    it; "" when they are no sysadmin now, or have no connection that works. Only run_service/merge_as.py asks, once the
    gate said whose approval lets the change merge. Every other call goes by `of` and `for_repo`."""
    from meta_harness.planner import muxxy_devs

    with db.session(autocommit=True) as conn:
        if who.lower() not in muxxy_devs.sysadmins(conn):
            return ""
        # A connection is kept under the email the console signed them in with, in any case.
        row = conn.execute(
            "SELECT identity FROM planner.github_connection WHERE lower(identity) = lower(%s) AND state = 'connected'",
            (who,),
        ).fetchone()
    return str(row[0]) if row and connected(str(row[0])) else ""


def of_goal(goal_id: str | None) -> str:
    """Whose connection the goal uses (`of`); empty when it uses the App, or there is no goal."""
    if not goal_id:
        return ""
    held = _held.get(goal_id)
    if held and time.monotonic() - held[0] < HELD_SECONDS:
        return held[1]
    with db.session(autocommit=True) as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT acts_as, owner, created_by, repos FROM planner.goal WHERE id = %s", (goal_id,))
        row = cur.fetchone()
    who = of(row) if row else ""
    _held[goal_id] = (time.monotonic(), who)
    return who


def of_label(label: str) -> str:
    """Whose connection a task of no goal uses, from the label of the operator's key that made it: a sysadmin's, when
    the label is a sysadmin's email and they have connected GitHub. A connection that no longer works is still named,
    so the task asks them to connect again. Any other label, a service's name included, uses the App."""
    from meta_harness.planner import github_api

    if not label.strip() or _role(label) != access_levels.ADMIN:
        return ""
    # A connection is kept under the email the console signed them in with, and a key's label is typed by hand.
    row = github_api.row_of(label) or github_api.row_of(label.strip().lower())
    return row["identity"] if row is not None and row["state"] != "pending" else ""


def of_task_row(task: dict[str, Any]) -> str:
    """Whose connection a task uses, from its row: its goal's, or for a task of no goal its key's (`of_label`)."""
    if task.get("goal_id"):
        return of_goal(str(task["goal_id"]))
    return of_label(str(task.get("caller") or ""))


def of_task(task_id: str | None) -> str:
    """Whose connection a task uses, by its id (`of_task_row`)."""
    if not task_id:
        return ""
    with db.session(autocommit=True) as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT goal_id, caller FROM tasks.task WHERE id = %s", (task_id,))
        row = cur.fetchone()
    return of_task_row(row) if row else ""


def named_by(fn: Callable[..., Any], args: Sequence[Any]) -> tuple[str, str]:
    """The goal and the task an activity's arguments name, "" for none: a parameter called goal_id or task_id, or a
    request that holds one. A goal named anywhere comes first, as a task's access is its goal's."""
    try:
        names = list(inspect.signature(fn).parameters)
    except (TypeError, ValueError):
        names = []
    goal_id = task_id = ""
    for name, value in zip(names + [""] * len(args), args):
        if isinstance(value, str):
            goal_id = goal_id or (value if name == "goal_id" else "")
            task_id = task_id or (value if name == "task_id" else "")
        else:
            goal_id = goal_id or str(getattr(value, "goal_id", "") or "")
            task_id = task_id or str(getattr(value, "task_id", "") or "")
    return goal_id, task_id


def of_activity(fn: Callable[..., Any], args: Sequence[Any], workflow_task: str = "") -> str:
    """The operator an activity acts as: the goal or the task its arguments name (`named_by`), or else the task whose
    workflow runs it. Each activity runs in one task's workflow, so an activity whose arguments carry no id, such as
    resume_state(task_id) before a Merge, still acts as that task's goal and never falls back to the GitHub App."""
    goal_id, task_id = named_by(fn, args)
    if goal_id:
        return of_goal(goal_id)
    return of_task(task_id or workflow_task)


def set_for(goal_id: str, identity: str) -> None:
    """Record the operator a goal acts as."""
    with db.session(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET acts_as = %s WHERE id = %s", (identity, goal_id))
    _held.pop(goal_id, None)


def forget() -> None:
    """Drops what is remembered of whom each goal acts as, once a person's role changed (`of`)."""
    _held.clear()


def connected(identity: str) -> bool:
    """Whether the operator has a working GitHub connection."""
    from meta_harness.planner import github_api

    try:
        return github_api.token_of(identity) is not None
    except github_user.GitHubUserError:
        return False


def may_change_workflows(identity: str) -> bool:
    """Whether the operator's GitHub connection may push a change to a workflow file."""
    from meta_harness.planner import github_api

    row = github_api.row_of(identity)
    if row is None or row["state"] != "connected":
        return False
    return github_user.may_change_workflows(row["scopes"])


def token(identity: str) -> str:
    """The operator's GitHub token.

    Raises:
        ActingError: They have no working connection.
    """
    from meta_harness.planner import github_api

    try:
        found = github_api.token_of(identity)
    except github_user.GitHubUserError as err:
        raise ActingError(str(err)) from err
    if found is None:
        raise ActingError(
            f"{identity} has no working GitHub connection, and this goal uses their GitHub access. "
            "Connect GitHub again in Settings, then try again"
        )
    return found


async def call(
    identity: str, method: str, path: str, transport: httpx.AsyncBaseTransport | None = None, **kwargs: Any
) -> Any:
    """A REST call to GitHub as the operator. Returns the parsed body.

    Raises:
        ActingError: The call failed. A refused token marks the connection broken, and the message says to
            connect again.
    """
    from meta_harness.planner import github_api

    async with github_app.client(f"token {token(identity)}", transport) as http:
        try:
            return await github_app._call(http, method, path, **kwargs)
        except github_app.GitHubAppError as err:
            if err.status == 401:
                github_api.mark_broken(identity)
                raise ActingError(
                    f"GitHub no longer accepts {identity}'s connection, and this goal uses their GitHub access. "
                    "Connect GitHub again in Settings, then try again",
                    status=401,
                ) from err
            raise ActingError(str(err), retryable=err.retryable, status=err.status) from err


async def github(apps: Any, repo: str, permissions: dict[str, str], method: str, path: str, **kwargs: Any) -> Any:
    """A REST call for the repo: as the operator the running work acts as (`for_repo`), else on the GitHub App's
    installation token with these permissions. Either way a failure is a GitHubAppError, so a caller handles
    one kind."""
    from meta_harness import work

    if not (who := for_repo(work.current().acts_as, repo)):
        return await apps.call(repo, permissions, method, path, **kwargs)
    try:
        return await call(who, method, path, **kwargs)
    except ActingError as err:
        raise github_app.GitHubAppError(str(err), retryable=err.retryable, status=err.status) from err
