"""Who the merge commit of a change to Muxxy's own repo credits, by GitHub login (meta_harness.logins).

The GitHub App opens a Muxxy dev's pull request, so GitHub credits the App's bot. The commit's message says whose work
it is: `Meta-Harness-By` names the goal's owner, and a `Co-authored-by` line credits each Muxxy dev who wrote it, at the
address GitHub gives the account for this, which shows no email. Who wrote it is the gate's own answer
(change_gate.Decision.standing): the goal's owner, the issue's authors and whoever steered a fix. A sysadmin is none of
them, since their own pull request is opened as them and GitHub credits them for it. On any other repo the commit says
neither.
"""

import asyncio
from typing import Any

from meta_harness import db, logins, owners
from meta_harness.planner import muxxy_devs
from meta_harness.planner.change_authors import Standing
from meta_harness.run_service import provenance
from meta_harness.work import Work

WORK = Work.for_deployment("crediting a merge to Muxxy's own repo")


def _owner(conn: Any, standing: Standing) -> str:
    """The goal's owner. The standing names every one but a sysadmin, and "" stands for a task of no goal and for a
    goal of Muxxy's own."""
    if standing.owner or not standing.sysadmins_own:
        return standing.owner
    row = conn.execute(
        "SELECT g.owner, g.created_by FROM tasks.task t JOIN planner.goal g ON g.id = t.goal_id WHERE t.id = %s",
        (standing.task_id,),
    ).fetchone()
    return owners.owner_of({"owner": row[0], "created_by": row[1]}) if row else ""


def _credited(standing: Standing) -> tuple[str, tuple[str, ...]]:
    """The goal owner's login, and each Muxxy dev who wrote the change as git names a co-author, the owner first. "" and
    none for people who have connected no GitHub account. An author Muxxy knows by no console account is no dev."""
    devs = sorted(standing.levels, key=lambda who: (who != standing.owner, who))
    with db.session(WORK, autocommit=True) as conn:
        owner = _owner(conn, standing).lower()
        accounts = {
            email: (login, user_id)
            for email, login, user_id in conn.execute(
                "SELECT lower(identity), login, user_id FROM planner.github_connection "
                "WHERE login IS NOT NULL AND lower(identity) = ANY(%s)",
                (sorted({owner, *devs}),),
            ).fetchall()
        }
    lines = [f"{accounts[who][0]} <{logins.noreply(*accounts[who])}>" for who in devs if who in accounts]
    return accounts.get(owner, ("", None))[0], tuple(dict.fromkeys(lines))


async def signed(repo: str, task_id: str, standing: Standing | None) -> provenance.Provenance:
    """The provenance of the change's merge commit, with whom it credits when the repo is Muxxy's own. standing: whose
    change it is, as the gate worked it out for this merge."""
    if standing is None or not muxxy_devs.on_muxxy([repo]):
        return provenance.Provenance(provenance.COMMIT, task=task_id)
    by, authors = await asyncio.to_thread(_credited, standing)
    return provenance.Provenance(provenance.COMMIT, task=task_id, by=by, co_authors=authors)
