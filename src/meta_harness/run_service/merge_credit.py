"""Who the merge commit of a change to Muxxy's own repo credits, by GitHub login (meta_harness.logins).

The GitHub App opens and merges a Muxxy dev's pull request, so GitHub credits the App's bot. The commit's message
says whose work it is: `Meta-Harness-By` names the goal's owner, and a `Co-authored-by` line credits each author, at
the address GitHub gives the account for this, which shows no email. A sysadmin's own pull request is opened as them,
so GitHub credits them and no line does. On any other repo the commit says neither.
"""

import asyncio
from typing import Any

from meta_harness import access_levels, db, logins, owners
from meta_harness.planner import muxxy_devs, users
from meta_harness.run_service import provenance
from meta_harness.work import Work

WORK = Work.for_deployment("crediting a merge to Muxxy's own repo")


def _authors(conn: Any, owner: str) -> list[str]:
    """The emails of the change's authors who are Muxxy devs: its goal's owner. A sysadmin is none."""
    return [owner] if users.role_of(conn, owner) == access_levels.MUXXY_DEV else []


def _credited(task_id: str, goal_id: str) -> tuple[str, tuple[str, ...]]:
    """The goal owner's login, and each author as git names a co-author. "" and none for a task of no goal, a goal of
    Muxxy's own, and a person who has connected no GitHub account."""
    with db.session(WORK, autocommit=True) as conn:
        row = conn.execute(
            "SELECT owner, created_by FROM planner.goal WHERE id = "
            "COALESCE((SELECT goal_id FROM tasks.task WHERE id = %s), %s)",
            (task_id, goal_id),
        ).fetchone()
        owner = owners.owner_of({"owner": row[0], "created_by": row[1]}) if row else ""
        if not owner or owners.is_system(owner):
            return "", ()
        authors = _authors(conn, owner)
        accounts = {
            email: (login, user_id)
            for email, login, user_id in conn.execute(
                "SELECT lower(identity), login, user_id FROM planner.github_connection "
                "WHERE login IS NOT NULL AND lower(identity) = ANY(%s)",
                (sorted({email.lower() for email in (owner, *authors)}),),
            ).fetchall()
        }
    lines = [
        f"{login} <{logins.noreply(login, user_id)}>"
        for login, user_id in (accounts[email.lower()] for email in authors if email.lower() in accounts)
    ]
    return accounts.get(owner.lower(), ("", None))[0], tuple(dict.fromkeys(lines))


async def signed(repo: str, task_id: str, goal_id: str) -> provenance.Provenance:
    """The provenance of the change's merge commit, with whom it credits when the repo is Muxxy's own."""
    if not muxxy_devs.on_muxxy([repo]):
        return provenance.Provenance(provenance.COMMIT, task=task_id)
    by, authors = await asyncio.to_thread(_credited, task_id, goal_id)
    return provenance.Provenance(provenance.COMMIT, task=task_id, by=by, co_authors=authors)
