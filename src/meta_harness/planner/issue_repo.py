"""Where an issue's work is done, when its goal's repos do not settle it.

A GitHub issue is in a repo, and its work is done there. An issue whose tracker keeps issues in projects takes its
repo from its goal (trackers/base.py, `repo_from_goal`): a Jira issue takes the repo its text names or the goal's
one repo (trackers/jira.py `repo_for`). Such an issue with no repo is held for one (`store.NO_REPO`). Its link
keeps a stand-in repo, no intake takes it, and only `store.place_link` lets it go on. This module holds the cause
of that hold a plan finds, and what a person's change to the goal's repos does for it.

- A planning run reads the goal's repos. When an issue's code is in none of them, its plan leaves the issue out
  with the kind `other_repo` (plans.OTHER_REPO). For an issue whose repo comes from its goal
  (plans.left_for_repo), `hold` holds it for its repo in the commit that saves the plan, and keeps the repos the
  run read as the ones its code is not in (`not_in_repos`). The issue is never left for a person: a step a person
  takes ends with Done, which closes the issue as done, and nobody did this work.
- While every one of the goal's repos is ruled out so (`elsewhere`), no plan is given the issue and its recorded
  reason stands.
- When a person changes the goal's repos, the issue stays the goal's (store.update), `place` gives it the one
  repo of the goal no plan ruled out for it, and the planner plans the goal again with `note` as the change asked
  for (service.py). With no such repo, or more than one, the issue stays held, and its need offers the goal's
  Repos field (actions.lifted_by). An issue held because its own text names no repo keeps the need it had:
  a change of repos does not place it (`ruled_out`).
- The sweep runs an issue in the repo Muxxy gave it, and a planning run plans it there (`given`).

- A plan can leave an issue for a person (`person_steps.HOLD`) under one set of repos, and that step can depend on
  them. When a person changes the goal's repos, `lift_person_holds` lifts the hold of each such open issue with no
  task that is not dropped or split and is in a repo the goal still has. The next plan or intake decides on the
  issue again, and holds it again if it still finds a person's step (planning.py). An issue in a removed repo
  that the person chose to keep stays held. `lift_person_hold` lifts one issue, for a card's button.

Muxxy never guesses where work runs: `place` moves an issue only when one repo is left.
"""

from typing import Any

import psycopg

from meta_harness import goal_repos
from meta_harness.planner import link_changes, person_steps, plans, splits, store

# What the recorded reason of an issue a plan found in another repo starts with (failures.hold_of reads it).
FOUND = "a plan found its code is not in the goal's repos"


def reason(repos: list[str], words: str) -> str:
    """Why an issue a plan found in another repo waits, as its link records it and its tracker is told
    (tracker_replies.py): the repos the plan read, then the planner's own words, which had the writing pass as
    the plan was saved (planning.plain_plan)."""
    return f"{FOUND} ({', '.join(repos)}). {words}".strip()


def read_by(task: dict[str, Any]) -> list[str]:
    """The repos a planning run read: the one it worked in and the ones it read besides (goal_repos.run_repos).
    These, and not the goal's repos as they are when its plan is saved, are the ones an issue's code is not in."""
    return [name for name in (task.get("repo"), *(task.get("reads") or [])) if name]


def hold(
    conn: psycopg.Connection,
    goal: dict[str, Any],
    items: list[dict[str, Any]],
    issues: list[dict[str, Any]],
    read: list[str],
    changed: list[link_changes.Change] | None = None,
) -> list[str]:
    """Hold for its repo each issue the plan's items leave out as work in another repo. issues: the issues the
    plan was made over, each with the repo its tracker gave it. read: the repos the planning run read
    (read_by). Returns the refs held. An issue whose task is under way is left as it is, and so is one another
    open goal holds: approving the plan says so (planning.approve)."""
    repo_of = {issue["ref"]: issue.get("repo") for issue in issues}
    held: list[str] = []
    for item in items:
        if not plans.left_for_repo(item):
            continue
        stand_in = goal_repos.item_repo(goal.get("repos") or [], repo_of.get(item["ref"]))
        try:
            why = reason(read, item["reason"])
            if store.hold_for_repo(conn, goal["id"], item["ref"], stand_in, why, read, changed):
                held.append(item["ref"])
        except store.GoalError:
            continue
    return held


def chosen(not_in: list[str]) -> str:
    """Why an issue went to the one repo left for it, as its row on the goal's page says (the link's
    `repo_reason`)."""
    return f"A plan found its code is not in {plans.listed(not_in)}, which leaves this repo."


def left(link: dict[str, Any], repos: list[str]) -> list[str]:
    """The goal's repos no plan ruled out for the issue, in the goal's order."""
    ruled_out = {name.lower() for name in link.get("not_in_repos") or []}
    return [repo for repo in repos if repo.lower() not in ruled_out]


def ruled_out(link: dict[str, Any] | None) -> bool:
    """Whether the issue is held for its repo because a plan found its code in none of the repos it read. Only
    this hold is one a change of the goal's repos lifts (`place`), so only its need offers the Repos field
    (actions.lifted_by). One held because its own text names no repo waits for its text."""
    return bool(link and link.get("held_kind") == store.NO_REPO and link.get("not_in_repos"))


def elsewhere(link: dict[str, Any] | None, repos: list[str]) -> bool:
    """Whether the issue is held because a plan found its code in none of these repos, the goal's. No plan is
    given it again, since it would find the same, and its recorded reason stands (sweep._take_in_one)."""
    return ruled_out(link) and not left(link or {}, repos)


def given(link: dict[str, Any] | None, repos: list[str]) -> str:
    """The repo Muxxy gave an issue whose tracker names none: the one its link holds with why
    (store.place_link), while the goal still names it. The sweep runs the issue there and a planning run plans
    it there. "" for an issue Muxxy gave no repo."""
    if not link or not link.get("repo_reason"):
        return ""
    return link["repo"] if link["repo"].lower() in {name.lower() for name in repos} else ""


def place(
    conn: psycopg.Connection, goal: dict[str, Any], changed: list[link_changes.Change] | None = None
) -> list[tuple[str, str]]:
    """Give each issue the goal holds for its repo the one repo of the goal no plan ruled out for it. Returns
    each issue placed with its repo. An issue no plan ruled a repo out for is left held: nothing says which of
    the goal's repos its work is in, and only its own text settles that (sweep._take_in_one)."""
    placed: list[tuple[str, str]] = []
    for link in store.links(conn, goal["id"]):
        if not ruled_out(link):
            continue
        fits = left(link, goal.get("repos") or [])
        if len(fits) == 1 and store.place_link(
            conn, goal["id"], link["ref"], fits[0], chosen(sorted(link["not_in_repos"])), changed
        ):
            placed.append((link["ref"], fits[0]))
    return placed


def lift_person_hold(
    conn: psycopg.Connection, goal_id: str, ref: str, changed: list[link_changes.Change] | None = None
) -> bool:
    """Lift the hold of one issue the goal holds for a person, so the next plan or intake decides on it again.
    Clears the hold's kind, reason and place, and the plan's decision on it (planned_at), so no earlier plan
    covers it and runs it as a task before a new plan decides. Returns False, changing nothing, unless the goal holds the issue
    open, with no task, not dropped and not split, held for a person."""
    with conn.transaction(), link_changes.noting(conn, ref, changed):
        done = conn.execute(
            "UPDATE planner.issue_link SET held_kind = NULL, held_reason = NULL, held_fix_at = NULL, planned_at = NULL "
            "WHERE ref = %s AND goal_id = %s AND state = 'open' AND task_id IS NULL AND NOT dropped "
            "AND held_kind = %s AND split_into IS NULL",
            (ref, goal_id, person_steps.HOLD),
        )
        return done.rowcount > 0


def lift_person_holds(
    conn: psycopg.Connection, goal: dict[str, Any], changed: list[link_changes.Change] | None = None
) -> list[str]:
    """Lift the hold of each issue the goal holds for a person whose repo the goal still has: a step a plan
    found under the old repos may not stand under the new ones. One in a removed repo, which the person chose
    to keep, stays held. Returns the refs lifted."""
    repos = {name.lower() for name in goal.get("repos") or []}
    return [
        link["ref"]
        for link in store.links(conn, goal["id"])
        if link.get("held_kind") == person_steps.HOLD
        and (link["repo"] or "").lower() in repos
        and lift_person_hold(conn, goal["id"], link["ref"], changed)
    ]


def note(placed: list[tuple[str, str]], lifted: list[str] | None = None) -> str:
    """The change a plan is asked to take in once issues were placed or had a hold lifted (goal_changes.add):
    where each placed one's work is done now, and which ones are free to plan again. The planning run reads it,
    and the plan's page shows it as what was asked for."""
    parts = [f"plan {plans.listed([f'{splits.short(ref)} in {repo}' for ref, repo in placed])}"] if placed else []
    if lifted:
        parts.append(f"plan again {plans.listed([splits.short(ref) for ref in lifted])}, which waited for a person")
    return f"The goal's repos changed: {'; '.join(parts)}."
