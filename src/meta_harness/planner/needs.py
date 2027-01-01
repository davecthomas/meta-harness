"""What needs the operator, across every goal and task: the one list every page reads.

    GET /v1/needs    everything that waits on the operator now, most urgent first, and apart from it
                     (`waiting`) the work a system outside Muxxy holds, which waits on nobody, and
                     (`informs`) for a sysadmin what happened that they should know, which asks nothing
                     (informs.py)
    POST /v1/sysadmin/informs/read    marks informing items read, so they leave the sysadmin's Inbox

The console once worked this out in seven places, each by its own rules: the browser for the Overview's list
and the header's inbox, the Task Manager for a goal's badge, two prompts' facts for the planner's words, and
more for the buttons. They disagreed on one page: the Overview's report said a plan waited for approval while
the list under it said nothing needed anyone. So one module decides, from the records, and every page that
says or counts what needs the operator reads its answer. A model may write the words around it. It does not
decide whether something needs the operator, or what the button is.

What decides: `actions.for_goal` for a goal (its plan, the planner's fix, its budget, its tasks and its held
issues) and `actions.for_task` for a task of no goal. For a task, the Task Manager's record of who has it
is the word (`actions.waits_on_operator`). Each item has what it asks (`asks`), what it is about (`title`),
one sentence on why (`what`), the action a page offers for it, and the goal and task it concerns.

A page reads the list again when the stream of changes names the needs (`CHANGES` in events/types.py), so it
reads nothing on a pace. Some changes have no event of their own, such as a stuck issue whose own step by
Muxxy did not start in time. The planner's `watch` pass reads the whole list on a pace and tells each change with a
`needs_changed` event.

Every open tab reads the list after the same change, so the route serves it kept for each person (`served`) until
the next change of those kinds, and for WATCH_SECONDS at most; the watch reads it fresh. A build reads the open
goals' tasks in one Task API read, and each goal's own rows in one session (`goal_rows`), so what grows with the
number of open goals is the database alone.
"""

import asyncio
import contextvars
import functools
import json
import logging
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field

from meta_harness import access_levels, acting, db, github_user, kept, outside, owners, spoken
from meta_harness.config import model_alerts
from meta_harness.events.client import newest_from_each
from meta_harness.shown import task_name
from meta_harness import said as plain_words
from meta_harness.health import destination
from meta_harness.planner import membership
from meta_harness.planner import (
    actions,
    budget,
    filings,
    goal_moves,
    informs,
    issue_standing,
    plan_pass,
    plan_questions,
    planning,
    plans,
    start_after,
    store,
    stuck,
)
from meta_harness.supervisor import failures, rules
from meta_harness.work import Work

log = logging.getLogger("meta_harness.planner")

# Every need of a goal, not the few a row on a page shows.
ALL = 50
# How many goals' needs are read at once (gather_both). Each goal waits on the Task API and the database, and one
# after another, a deployment with many open goals made the list take seconds.
GOALS_AT_ONCE = 6


def missing_scopes(goal: dict) -> list[str]:
    """The scopes in `github_user.SCOPE` that the GitHub connection the goal acts as lacks. None for a goal that
    acts as the GitHub App, for one whose operator has no working connection (that is another need), and for a
    deployment with no connection feature."""
    who = acting.of(goal)
    if not who or github_user.settings() is None:
        return []
    from meta_harness.planner import github_api

    row = github_api.row_of(who)
    if row is None or row["state"] != "connected":
        return []
    return github_user.missing_scopes(row["scopes"] or "")


def app_page(goal: dict) -> str:
    """The GitHub App's permission page for the goal's repos (app_page_of). Empty for a goal that names a person's
    connection."""
    return "" if acting.of(goal) else app_page_of(goal.get("repos") or [])


def app_page_of(repos: list[str]) -> str:
    """The permission page of the GitHub App that serves these repos, read at most once an hour
    (destination.app_pages). Empty when no App is configured or its page cannot be read."""
    from meta_harness import github_app

    try:
        if not github_app.apps_from_env():
            return ""
    except ValueError:
        return ""
    apps = github_app.GitHubApps()
    # The read runs in a thread that has no event loop, so it blocks nothing else.
    pages = destination.app_pages(lambda: asyncio.run(apps.pages()))
    return destination.app_page(pages, " ".join(repos))


def answers(goal: dict) -> bool:
    """Whether whoever is asking may answer any of the goal's needs: they may change it, or approve its changes
    (owners.py). A person who may only read a goal, such as a Muxxy dev reading a goal Muxxy runs on itself or a
    sysadmin reading another user's goal, is asked nothing about it: its needs are its owner's. A row that carries its
    `access` (owners.give) is not read again."""
    return access_levels.at_least(owners.access_of(goal), access_levels.APPROVE)


# A sysadmin's look at the goals outside their own list that wait for one (sysadmins_part).
FOR_SYSADMINS = Work.for_deployment("goals that wait for a sysadmin")


def for_sysadmins(need: dict) -> bool:
    """Whether a sysadmin alone answers the need, whoever owns its goal: what the deployment's GitHub App lacks
    (actions.for_app, actions.to_sysadmin), or a step on GitHub for an owner with no access there."""
    return need.get(actions.GIVEN_BY) == actions.SYSADMIN


# What a goal has that waits for a sysadmin (left_to_sysadmin), each a sentence of goal_standing.WAITS_SYSADMIN.
WORKFLOWS, THE_APP, ON_GITHUB = "workflows", "the_app", "on_github"


def _held_for_access(conn: Any, goal_id: str | None = None) -> list[str]:
    """The goals, or this one alone, with an open issue held until Muxxy may change a workflow file."""
    rows = conn.execute(
        "SELECT DISTINCT goal_id FROM planner.issue_link WHERE held_kind = 'access' AND state = 'open' "
        "AND task_id IS NULL AND NOT dropped AND (%s::text IS NULL OR goal_id = %s) ORDER BY goal_id",
        (goal_id, goal_id),
    ).fetchall()
    return [str(found) for (found,) in rows]


def left_to_sysadmin(goal: dict, tasks: list[dict]) -> str:
    """What the goal has that waits for a sysadmin, or "" for nothing: an issue that waits until the GitHub App may
    change a workflow file (WORKFLOWS), a task that stopped on what the App lacks (THE_APP), or a pull request that
    waits for a step on GitHub (ON_GITHUB). The line at the top of its page says it to a reader the goal asks nothing of
    (goal_standing.of): a sysadmin is asked instead. tasks: the goal's current ones."""
    if acting.of(goal):
        return ""
    waiting = [task for task in tasks if actions.waits_on_operator(task) and actions.for_sysadmin(goal, task)]
    if waiting:
        return THE_APP if any(actions.app_lacked(task) for task in waiting) else ON_GITHUB
    with db.session(autocommit=True) as conn:
        return WORKFLOWS if _held_for_access(conn, goal["id"]) else ""


def sysadmins_part(listed: set[str], waiting: list[dict]) -> list[dict]:
    """What a sysadmin alone gives (for_sysadmins) in each open goal outside the sysadmin's own list (`listed`), such as
    one of a user who works through the GitHub App: its owner is not asked, so without this nobody would be. Read as
    the deployment's own work, and only these needs of the goal's are kept. waiting: every task that waits on a person,
    which the list has read already. A sysadmin's holds every user's, and no other task of a goal decides these needs,
    so this asks the Task API nothing."""
    stopped: dict[str, list[dict]] = {}
    for task in waiting:
        if task.get("goal_id") and (task.get("standing") or {}).get("situation") in rules.FOR_SYSADMIN:
            stopped.setdefault(str(task["goal_id"]), []).append(task)
    found: list[dict] = []
    with FOR_SYSADMINS.run():
        with db.session(autocommit=True) as conn:
            goals = [store.get(conn, goal_id) for goal_id in sorted({*_held_for_access(conn), *stopped} - listed)]
        for goal in goals:
            if asks_of(goal) and not acting.of(goal):
                theirs, _, _ = _needs_part(goal, functools.partial(membership.current, stopped.get(goal["id"], [])))
                found += [need for need in theirs if for_sysadmins(need)]
    return found


def for_all(action: str, found: list[dict]) -> dict | None:
    """The goal's one need that answers an issue's step (issue_standing.Standing.action) for all its issues, such as the
    decision on its plan: it names no issue."""
    if action == "approve_plan":
        return plan_need(found)
    return next((need for need in found if action and need["action"] == action and not need.get("ref")), None)


def for_reader(goal: dict, found: list[dict], tasks: list[dict] | None = None) -> list[dict]:
    """The goal's needs that the person reading them can answer. What a sysadmin alone gives (for_sysadmins), such as a
    permission of the GitHub App, is asked of each sysadmin reading the goal, whoever owns it, and of nobody else. The
    rest go by what the reader may do with the goal (_by_access). Work that names nobody, such as the planner's watch,
    reads every need."""
    if owners.asking() is None:
        return found
    theirs = _by_access(goal, found, tasks)
    if not owners.asking_admin():
        return theirs
    return [need for need in found if for_sysadmins(need) or need in theirs]


def _by_access(goal: dict, found: list[dict], tasks: list[dict] | None = None) -> list[dict]:
    """The needs whoever is asking can answer by what they may do with the goal. One who may only read the goal is
    asked nothing, such as a sysadmin reading another user's goal, whose needs are its owner's, and one who may approve
    its changes but not change it is asked only for those approvals (actions.approves, by the goal's tasks). A need for
    a scope of a GitHub connection is theirs only when the goal acts as their connection (acting.of). Its button
    connects the GitHub account of whoever presses it. For anyone else that changes nothing, and the need stays (First
    principles 6). One a sysadmin alone answers is nobody's here (for_reader). A project's pick-up status is chosen only
    by a sysadmin, in Issue trackers: the goal's plan tells anyone else why it waits (actions.PICKUP_SAID)."""
    found = [need for need in found if not for_sysadmins(need)]
    reader = owners.asking() or ""
    held = owners.access_of(goal)
    if not access_levels.at_least(held, access_levels.APPROVE):
        return []
    if held == access_levels.APPROVE:
        by_id = {str(task.get("id")): task for task in tasks or []}
        found = [need for need in found if actions.approves(need, by_id.get(str(need.get("task_id") or "")))]
    # Choosing a pick-up status is a change of the trackers configuration.
    if not owners.changes_area("trackers"):
        found = [need for need in found if need["action"] != actions.CHOOSE_PICKUP]
    if acting.of(goal).strip().lower() == reader.strip().lower():
        return found
    return [need for need in found if need["action"] != "grant_github"]


@dataclass(frozen=True)
class GoalRows:
    """The planner's own rows a goal's needs are worked out from (of_goal): its issues' links, its latest plan, the
    goals it waits for, whether its Start would find something to plan, and its plan's open suggestion."""

    links: list[dict]
    plan: dict | None
    awaited: list[dict]
    startable: bool
    suggestion: dict | None


def _goal_records(conn: Any, goal: dict) -> tuple[list[dict], dict | None, list[dict], bool]:
    """The goal's links, latest plan, the goals it waits for and whether its Start would find something to plan,
    read on one connection."""
    links = issue_standing.with_tries(store.links(conn, goal["id"]))
    plan = plans.latest(conn, goal["id"])
    waits = bool(goal.get("start_after"))
    awaited = start_after.standing(conn, goal) if waits else []
    # Whether its Start would find something to plan, which decides whether Start now is its need.
    startable = start_after.startable(conn, goal) if waits else True
    return links, plan, awaited, startable


def goal_rows(goal: dict) -> GoalRows:
    """The goal's rows (GoalRows), read in one session, so the plan is read once: gather_both reads each goal's this
    way, where a session for each row once made the list's time grow with the number of open goals."""
    from meta_harness.planner import suggestions

    with db.session(autocommit=True) as conn:
        links, plan, awaited, startable = _goal_records(conn, goal)
        read, _ = planning.as_read(goal, plan, None)
        suggestion = suggestions.of_plan(conn, goal["id"], plan) if plan_pass.planning(read) else None
    return GoalRows(links, plan, awaited, startable, suggestion)


def of_goal(goal: dict, tasks: list[dict], most: int = ALL, rows: GoalRows | None = None) -> list[dict]:
    """What the goal needs now from the person reading it, from its records and these tasks of its
    (actions.for_goal). Every page that shows a goal's needs reads them here: its list, its Board and the
    Overview. rows: the goal's rows when the caller read them already (goal_rows); read here when None.

    The goal is most often read well before its plan (gather_both reads every goal, then each goal's tasks), so
    the plan read decides whether the planner is still writing it (planning.as_read)."""
    from meta_harness.planner import suggestions

    if rows is None:
        with db.session(autocommit=True) as conn:
            links, plan, awaited, startable = _goal_records(conn, goal)
        planned = plan_pass.planning(planning.as_read(goal, plan, None)[0])
        rows = GoalRows(links, plan, awaited, startable, suggestions.current(goal["id"]) if planned else None)
    goal, found = recorded(goal, tasks, rows, most)
    return for_reader(goal, without_steps_muxxy_takes(goal, found), tasks)


def recorded(goal: dict, tasks: list[dict], rows: GoalRows, most: int = ALL) -> tuple[dict, list[dict]]:
    """The goal as its needs read it, and what its records ask for, whoever reads them and whether or not Muxxy takes a
    step of them itself (of_goal). The stuck check reads them so too (stuck.look): an issue one of them asks about is
    not stuck, whoever answers it."""
    goal, _ = planning.as_read(goal, rows.plan, None)
    plan = rows.plan
    if plan_pass.planning(goal):
        from meta_harness.planner import plan_review

        plan = plan_review.marked(goal["id"], plan, goal)
    if "budget_state" not in goal:
        goal = budget.view(dict(goal), goal.get("budget_policy") or "block")
    from meta_harness.planner import base_fix, check_limits, stages

    return goal, actions.for_goal(
        goal,
        rows.links,
        tasks,
        plan,
        rows.suggestion,
        most,
        base_fix.needs_asking(goal),
        missing_scopes(goal),
        rows.awaited,
        rows.startable,
        records=stuck.records_of(goal, rows.links),
        runs=stuck.runs_of(goal, rows.links),
        limits=check_limits.for_goal(goal),
        stage=stages.asks(goal),
        app_page=app_page(goal),
    )


def without_steps_muxxy_takes(goal: dict, found: list[dict]) -> list[dict]:
    """The needs, less the plan's step when Muxxy takes it itself at YOLO (yolo.for_page): no page asks the
    owner for a step Muxxy is taking. Every list of a goal's needs passes through this, whoever wrote it."""
    from meta_harness.planner import yolo

    if yolo.acting(goal):
        return [need for need in found if need.get("action") not in yolo.PLAN_NEEDS]
    return found


def by_id(goal_id: str, tasks: Any, most: int = ALL) -> tuple[dict, list[dict]]:
    """The goal, and what it needs now. tasks: the Task API client."""
    with db.session(autocommit=True) as conn:
        goal = store.get(conn, goal_id)
    return goal, of_goal(goal, membership.current(tasks.list(None, goal_id, None)), most)


def asks_of(goal: dict) -> bool:
    """Whether the goal asks a person for anything: it is open, or it stopped after a stage and waits for its next
    stage's button (Plan this document, Build this plan), or it waits to start after other goals. A paused goal holds
    its work on purpose and asks only for its Resume, which its page says. The list of needs and the goal's Board read
    this one rule, so the header's count and the Board's Needs attention never disagree."""
    return (
        goal["status"] in store.RUNNING_GOAL_STATUSES
        or goal_moves.stopped_after_stage(goal)
        or bool(goal.get("start_after"))
    )


# The needs that ask about a goal's plan: its approval, its fix, the planner's fix to it, its question, and an issue
# its tasks wait on.
PLAN_ACTIONS = ("approve_plan", "fix_plan", "accept_fix", "answer_plan", "settle_wait")


def plan_need(found: list[dict]) -> dict | None:
    """The need that asks the operator about a goal's plan, or None while its plan waits on nobody. The line at the
    top of the goal's page names it and draws its button (goal_standing.of)."""
    return next((need for need in found if need["action"] in PLAN_ACTIONS), None)


# How many of the newest settings reports are read. A service sends one as it starts and one for each change of its
# settings, so each service's newest is among them.
SETTINGS_REPORTS = 100


def settings_reports(events: Any) -> list[dict]:
    """Each service's newest `settings_checked` report: which of its settings fell back to their default."""
    sent = newest_from_each(
        events, "settings_checked", SETTINGS_REPORTS, lambda e: str((e.get("payload") or {}).get("service") or "")
    )
    return [newest[0].get("payload") or {} for newest in sent.values()]


def held_by(task: dict) -> str | None:
    """The id of the outside system that holds the task (outside.IDS), or None: the Task Manager found it to
    wait on one, or the scheduler holds its start for one."""
    standing = task.get("standing") or {}
    system = None
    if standing.get("owner") == "outside":
        system = str(standing.get("system") or standing.get("outside") or "")
    held = task.get("held") or {}
    if not system and task.get("status") == "queued" and held.get("kind") == "outside":
        system = str((held.get("detail") or {}).get("system") or "")
    # A stored id the registry no longer lists (a system since removed) reads as no system.
    return system if outside.get(system) else None


def _waits(system: str, action: str, title: str, goal: dict | None, **about: str) -> dict:
    """One piece of held work in a need's shape, with the system that holds it. It asks nothing."""
    item = {
        "what": outside.waits(system),
        "ref": about.get("ref", ""),
        "action": action,
        "task_id": about.get("task_id", ""),
        "pr_url": about.get("pr_url", ""),
        "asks": "",
        "title": title,
        "goal_id": (goal or {}).get("id") or "",
        "goal": ((goal or {}).get("title") or ((goal or {}).get("statement") or "")[:120]) if goal else "",
        "held_by": system,
    }
    if about.get("repo"):
        item["repo"] = about["repo"]
    return {**item, "key": f"waiting:{about.get('task_id') or about.get('ref') or about.get('repo') or title}"}


def waiting_of_goal(goal: dict, tasks: list[dict], links: list[dict] | None = None) -> list[dict]:
    """The goal's work that an outside system holds: its tasks that wait on one, its issues held because the
    code host did not answer, and its repos whose default-branch checks an outage holds. None of it is a need."""
    from meta_harness.run_service import base_repair

    found = []
    if links is None:
        with db.session(autocommit=True) as conn:
            links = store.links(conn, goal["id"])
    for task in tasks:
        if task.get("status") in ("closed", "canceled"):
            continue
        if system := held_by(task):
            name = task_name(task)
            found.append(
                _waits(system, "open_task", name, goal, task_id=task["id"], ref=task.get("external_ref") or "",
                       pr_url=task.get("pr_url") or "")
            )  # fmt: skip
    for link in links:
        system = failures.system_of(link)
        if system and link.get("state") == "open" and not link.get("task_id"):
            found.append(_waits(system, "open_issue", link.get("title") or link["ref"], goal, ref=link["ref"]))
    for repo in goal.get("repos") or []:
        if system := base_repair.held_by(repo):
            found.append(_waits(system, "open_repo", repo, goal, repo=repo))
    return found


# System health's needs, kept for admins alone. They read its rows, which a health event changes, and its settings,
# which a save changes (config_changed). A problem with one of Muxxy's own systems leaves
# them a day after it last happened, which no event says, so a kept answer also stands for this long at most.
_health_answers = kept.Answers()
HEALTH_KINDS = ("health", "config")
HEALTH_KEPT_SECONDS = 60.0


def _health_needs() -> list[dict]:
    """System health's needs, read from its rows and settings. The caller keeps them."""
    from meta_harness.health import filing as health_filing, presentation
    from meta_harness.health import settings as health_settings

    with db.session(autocommit=True) as conn:
        rows = presentation.listed(conn)
    try:
        how = health_filing.mode(health_settings.current())
    except Exception as err:  # noqa: BLE001 - the problems' needs still show, as with filing off
        log.warning(
            "could not read System health's settings: %s",
            err,
            extra={"problem": "setup", "fix_at": "config:system_health"},
        )
        how = health_filing.OFF
    return actions.for_health(rows, how)


def _health_seconds(needs: list[dict]) -> float:
    """Do not let a cached ask outlive its decision when an event goes missing."""
    now = datetime.now(UTC)
    remaining = [
        (datetime.fromisoformat(item["valid_until"]) - now).total_seconds()
        for item in needs
        if item.get("selection") and item.get("valid_until")
    ]
    return max(0.0, min([HEALTH_KEPT_SECONDS, *remaining]))


def health_part() -> list[dict]:
    """System health's high problems and problems with Muxxy's own systems: the deployment's, so a sysadmin's
    alone. Kept until a change of a kind in HEALTH_KINDS. One need says when they cannot be read, so an empty
    list is not taken for a clean one."""
    try:
        return [
            {**need, "goal": ""}
            for need in _health_answers.answer(
                ("health",),
                kept.audience(access_levels.ADMIN, ""),
                lambda: (_health_needs(), True),
                kinds=HEALTH_KINDS,
                seconds=_health_seconds,
            )
        ]
    except Exception as err:  # noqa: BLE001 - the goals' and tasks' needs are still the answer
        log.warning("could not read System health's problems: %s", err, extra={"problem": "defect"})
        # An empty list must not read as a clean one: the Health page itself says what it cannot read.
        what = "The planner could not read System health's problems. The Muxxy Health page says why."
        return [{**actions.health_need(what, "Cannot read System health", "health:unread"), "goal": ""}]


# An invite with no recorded send this long after it was made is a need for every sysadmin.
UNSENT_AFTER = timedelta(hours=24)


def invites_part() -> list[dict]:
    """The invites no one recorded sending after UNSENT_AFTER. Read from the rows each time: the watch crosses
    the 24 hours with no event, and a send or a sign-in changes the answer."""
    from meta_harness.planner import users

    try:
        with db.session(autocommit=True) as conn:
            rows = users.unsent(conn, UNSENT_AFTER)
        return actions.for_unsent_invites(rows)
    except Exception as err:  # noqa: BLE001 - the other needs are still the answer
        log.warning("could not read the invites not sent: %s", err, extra={"problem": "defect"})
        return []


def servers_part() -> list[dict]:
    """What the servers for task sandboxes need of a sysadmin (costs/autoscale.py needs): one to add or remove with
    auto-scaling off, a limit the work needs more than, and a change Muxxy could not make."""
    from meta_harness.costs import autoscale

    try:
        with db.session(autocommit=True) as conn:
            found = autoscale.needs(conn, datetime.now(UTC))
        return [
            *actions.for_servers(found["room"]),
            *actions.for_servers_limit(found["limit"]),
            *actions.for_failed_servers(found["failed"]),
        ]
    except Exception as err:  # noqa: BLE001 - the other needs are still the answer
        log.warning("could not read the size of VM the work needs: %s", err, extra={"problem": "defect"})
        return []


def gather(tasks: Any, events: Any = None) -> list[dict]:
    """Everything that needs the operator now (gather_both, without what waits on nobody)."""
    return gather_both(tasks, events)[0]


# The reads a build of the list could not make, for the build served asks for (served): a list a failed read left a
# part out of is served and never kept. None outside such a build.
_unread: contextvars.ContextVar[list[str] | None] = contextvars.ContextVar("needs_unread", default=None)


def _missed(what: str) -> None:
    """Notes a read this build of the list could not make (_unread)."""
    if (unread := _unread.get()) is not None:
        unread.append(what)


def gather_both(tasks: Any, events: Any = None) -> tuple[list[dict], list[dict]]:
    """Everything that needs the operator now, and apart from it the work an outside system holds.

    The needs: each open goal's, then each task of no goal that waits on the operator, then each setting a
    service runs on the default for. A problem a service logged is no need: it is a fact about the deployment,
    listed on the sysadmin's Health page (planner/health_api.py), and reaches this list only as a decision. A
    goal that cannot be read is logged and left out; the rest are still listed. The held work is in no need: it
    is listed by itself, each item with the system that holds it (`held_by`), so a page can show it without
    deciding anything. Each read that failed is noted for served (_missed)."""
    found: list[dict] = []
    held: list[dict] = []
    with db.session(autocommit=True) as conn:
        goals = [goal for goal in store.list_goals(conn, list(store.OPEN_GOAL_STATUSES)) if asks_of(goal)]
    # A goal its reader may only read asks them nothing, and its held work is no part of their list either. Their
    # access to every goal comes from one read (owners.give), which each goal's part reads again.
    owners.give(goals)
    goals = [goal for goal in goals if answers(goal)]
    if goals:
        tasks_of = _tasks_of(tasks, goals)
        # Each goal in a copy of the caller's context, so it is read as the same work, by the same reader.
        with ThreadPoolExecutor(max_workers=GOALS_AT_ONCE, thread_name_prefix="needs") as pool:
            parts = [
                pool.submit(contextvars.copy_context().run, _goal_part, goal, functools.partial(tasks_of, goal["id"]))
                for goal in goals
            ]
            for goal, part in zip(goals, parts, strict=True):
                its_needs, its_held, read = part.result()
                found += its_needs
                held += its_held
                if not read:
                    _missed(goal["id"])
    # Read once, for the tasks of no goal and for what waits for a sysadmin.
    waiting: list[dict] = []
    try:
        waiting = tasks.held_by("operator")
    except Exception as err:  # noqa: BLE001 - the goals' needs are still the answer
        _missed("held by operator")
        log.warning(
            "could not read the tasks of no goal that wait on the operator: %s", err, extra={"problem": "outside"}
        )
    if owners.asking_admin():
        found += sysadmins_part({goal["id"] for goal in goals}, waiting)
    try:
        for task in tasks.held_by("outside"):
            if not task.get("goal_id") and (system := held_by(task)):
                held.append(_waits(system, "open_task", task.get("title") or task["id"], None, task_id=task["id"]))
    except Exception as err:  # noqa: BLE001 - the needs are still the answer
        _missed("held by outside")
        log.info("the tasks of no goal that an outage holds could not be read, and are read again: %s", err)
    for task in waiting:
        if not task.get("goal_id"):
            found += [{**need, "goal": ""} for need in actions.for_task(task)]
    if events is not None:
        try:
            reports = settings_reports(events)
            if any(r.get("defaulted") for r in reports) and owners.changes_area(access_levels.HEALTH):
                from meta_harness.health import presentation

                with db.session() as conn:
                    reports = presentation.unrelated_settings(conn, reports)
            found += [{**need, "goal": ""} for need in actions.for_settings(reports)]
        except Exception as err:  # noqa: BLE001 - the goals' and tasks' needs are still the answer
            _missed("settings reports")
            log.warning("could not read the services' settings reports: %s", err, extra={"problem": "outside"})
            found += [{**n, "goal": ""} for n in _unreadable("settings reports", err)]
        found += [{**need, "goal": ""} for need in unmoved_part(events)]
    # Filing, sending and dismissing a problem are changes of Muxxy Health, which a Muxxy dev only reads.
    if owners.asking() is not None and owners.changes_area(access_levels.HEALTH):
        found += health_part()
    # Only a sysadmin changes users, so only a sysadmin is asked, and each one sees every unsent invite.
    if owners.changes_area(access_levels.USERS):
        found += [{**need, "goal": ""} for need in invites_part()]
    if owners.changes_area("ai_models"):
        try:
            found += [{**need, "goal": ""} for need in actions.for_models(model_alerts.in_use())]
        except Exception as err:  # noqa: BLE001 - the rest of the list still stands
            _missed("models in use")
            log.warning("could not check which models need replacing: %s", err, extra={"problem": "defect"})
    # Only a sysadmin adds and removes servers, on the Scale and cost page.
    if owners.changes_area(access_levels.SCALE):
        found += [{**need, "goal": ""} for need in servers_part()]
    # Held work is in no need, whatever listed it: the served list is the last word.
    waits = {item["task_id"] for item in held if item["task_id"]} | {item["ref"] for item in held if item["ref"]}
    found = [
        n for n in found if not ((n.get("task_id") and n["task_id"] in waits) or (n.get("ref") and n["ref"] in waits))
    ]
    found = one_each(found)
    seen: set[str] = set()
    apart = [item for item in held if not (item["key"] in seen or seen.add(item["key"]))]
    return [{**need, "key": key_of(need), "said": actions.said_of(need)} for need in found], apart


def _tasks_of(tasks: Any, goals: list[dict]) -> Callable[[str], list[dict]]:
    """Each of these goals' current tasks (membership.current), by goal id, from one read of the Task API for these
    goals alone (TaskClient.of_goals). A read for each goal grew with the number of open goals, and a read of every
    task with the closed tasks of ended goals. When the read fails, each goal's read raises its error, so each goal is
    logged and left out, as when its own read failed (_needs_part)."""
    wanted = {goal["id"] for goal in goals}
    try:
        # Each task is checked again for its goal: a task service from before goal_ids, still running while a deploy
        # restarts the services one at a time, answers with every task.
        found = membership.current([task for task in tasks.of_goals(sorted(wanted)) if task.get("goal_id") in wanted])
    except Exception as err:  # noqa: BLE001 - each goal's part logs it (_needs_part)
        failed = err

        def unread(goal_id: str) -> list[dict]:
            raise failed

        return unread
    by_goal: dict[str, list[dict]] = {goal_id: [] for goal_id in wanted}
    for task in found:
        by_goal[task["goal_id"]].append(task)
    return by_goal.__getitem__


def _needs_part(goal: dict, read: Callable[[], list[dict]]) -> tuple[list[dict], list[dict] | None, GoalRows | None]:
    """One goal's needs, each with the goal's title, the goal's current tasks they are worked out from, and its rows
    (goal_rows). read: reads those tasks, already through membership.current. A goal that cannot be read is logged
    and has no needs and None, so the other goals' are still listed."""
    title = goal.get("title") or (goal.get("statement") or "")[:120]
    try:
        its_tasks = read()
        rows = goal_rows(goal)
        return [{**need, "goal": title} for need in of_goal(goal, its_tasks, rows=rows)], its_tasks, rows
    except Exception as err:  # noqa: BLE001 - one goal's trouble does not hide the others' needs
        # Most often the task API did not answer.
        log.warning(
            "could not read what goal %s needs: %s: %s",
            goal["id"],
            type(err).__name__,
            err,
            extra={"problem": "outside"},
        )
        return [], None, None


def _goal_part(goal: dict, read: Callable[[], list[dict]]) -> tuple[list[dict], list[dict], bool]:
    """One goal's part of gather_both: its needs, the work an outside system holds of it, and whether both were read.
    read: reads the goal's current tasks. A goal that cannot be read has no part (_needs_part)."""
    found, its_tasks, rows = _needs_part(goal, read)
    if its_tasks is None or rows is None:
        return [], [], False
    try:
        return found, waiting_of_goal(goal, its_tasks, rows.links), True
    except Exception as err:  # noqa: BLE001 - the needs are still the answer
        log.info("goal %s: what an outage holds of it could not be read, and is read again: %s", goal["id"], err)
        return found, [], False


def unmoved_part(events: Any) -> list[dict]:
    """The issues Muxxy filed that wait before their project's pick-up status (filings.unmoved), and that no open
    goal holds. Only a sysadmin is told: the issues are the deployment's, and the fix is in the trackers
    configuration. One an open goal holds is asked about on that goal's page, to its owner (filings.unmoved_of)."""
    if not owners.changes_area("trackers"):
        return []
    try:
        found = filings.unmoved(events)
        if found:
            with db.session(autocommit=True) as conn:
                held = store.holders(conn, [item["ref"] for item in found])
            found = [item for item in found if item["ref"] not in held]
        return actions.for_unmoved(found)
    except Exception as err:  # noqa: BLE001 - the rest of the list is still the answer
        # The settings reports come from the same events, and their need already says the events cannot be read.
        log.warning("could not read the issues Muxxy could not move: %s", err, extra={"problem": "outside"})
        return []


def one_each(found: list[dict]) -> list[dict]:
    """The needs with each missing GitHub permission once, however many goals act as that connection: its first
    need stays, naming and counting the issues of every goal held for it. It lists every such goal (`goal_ids`),
    so each goal's page shows it: a page picks a goal's needs by goal, and `goal_id` names only the first."""
    first: dict[str, dict] = {}
    out = []
    for need in found:
        if need["action"] != "grant_github":
            out.append(need)
        elif need["signature"] not in first:
            goal_ids = [need["goal_id"]] if need.get("goal_id") else []
            first[need["signature"]] = need = {**need, "issues": list(need.get("issues") or []), "goal_ids": goal_ids}
            out.append(need)
        else:
            merged = first[need["signature"]]
            merged["issues"] += need.get("issues") or []
            merged["what"] = actions.scope_said(merged["scope"], len(merged["issues"]))
            if need.get("goal_id") and need["goal_id"] not in merged["goal_ids"]:
                merged["goal_ids"].append(need["goal_id"])
    return out


def _unreadable(what: str, err: Exception) -> list[dict]:
    """A need that says the services' `what` could not be read, so an empty list is not taken for a clean one.
    Only a sysadmin (or a service's own work) is told: the events are the deployment's."""
    if owners.asking() is not None and not owners.asking_admin():
        return []
    text = f"The planner could not read the services' {what}. Check the event service."
    return [
        {
            "what": text,
            "ref": "",
            "action": "check_events",
            "task_id": "",
            "pr_url": "",
            "asks": actions.ASKS["check_events"],
            "title": f"Cannot read {what}",
            "goal_id": "",
            "search": "could not read the services",
            "signature": f"unreadable:{what}",
        }
    ]


def key_of(need: dict) -> str:
    """A need's name for a page to keep its row by: the task, else the issue, else the repo it is about, else the goal
    and what is asked. A Board card names the need it offers by it (board.place, `need_key`), so no page matches one by
    its fields."""
    if need["action"] == "grant_github":
        return f"grant_github:{need['signature']}"
    if need["action"] == plan_questions.NEED:
        # The issue is outside the goal, so two goals' plans may each ask about it.
        return f"{need['action']}:{need['goal_id']}:{need['ref']}"
    if need["action"] == actions.ANSWER_DOCUMENT:
        # A review asks its questions one at a time: words typed for one are never another's.
        return f"{need['action']}:{need['goal_id']}:{need['question']['key']}"
    about = (
        need.get("task_id")
        or need.get("ref")
        or need.get("repo")
        or need.get("goal_id")
        or need.get("signature")
        or need.get("title")
        or ""
    )
    return f"{need['action']}:{about}"


# How often the planner reads the whole list, so a change that no event says is told (watch).
WATCH_SECONDS = 60.0
# The event that tells every page showing a goal's needs, or the deployment's own, that they changed.
CHANGED = "needs_changed"
# Each goal's needs and held work at the watch's last reading, by goal id ("" for those of no goal). None before
# its first reading.
_watched: dict[str, str] | None = None
_watch_lock = threading.Lock()


def watch(tasks: Any, events: Any) -> list[str]:
    """One turn of the planner's needs watch (`passes.every`): reads the whole list as the deployment, and tells
    each goal whose needs or held work changed since the last reading with a `needs_changed` event, and the
    deployment's own needs with one that names no goal. Returns the goal ids told, "" for the deployment's own.

    Most changes have an event of their own, and a page reads the list again at once. The rest change with
    time, or with a write that records no event: an issue nothing moved for long enough to be stuck, a split Muxxy
    promised that is now late, a failing base the sweep noted. This tells those, so no page reads the list on a
    pace of its own."""
    global _watched
    found, held = gather_both(tasks, events)
    by_goal: dict[str, list[dict]] = {}
    for item in [*found, *health_part(), *held]:
        # A need that several goals share (one_each) is told to each of them.
        for goal_id in item.get("goal_ids") or [str(item.get("goal_id") or "")]:
            by_goal.setdefault(goal_id, []).append(item)
    now = {
        goal_id: json.dumps(sorted(items, key=lambda i: str(i.get("key") or "")), sort_keys=True, default=str)
        for goal_id, items in by_goal.items()
    }
    with _watch_lock:
        before, _watched = _watched, now
    if before is None:
        return []
    told = sorted(goal_id for goal_id in set(before) | set(now) if before.get(goal_id) != now.get(goal_id))
    for goal_id in told:
        if goal_id:
            events.emit(CHANGED, {"goal_id": goal_id}, actor="planner", tags={"goal_id": goal_id})
        else:
            events.emit(CHANGED, {}, actor="planner")
    return told


def forget_watch() -> None:
    """Forget the watch's last reading: a test starts from none."""
    global _watched
    with _watch_lock:
        _watched = None


# Whether the last read of what informs a sysadmin failed, so an outage is logged once and not at every poll.
_informs_down = threading.Event()


def informing(events: Any, who: str) -> list[dict]:
    """What informs this user and asks nothing (informs.py): for whoever reads it (access_levels.INFORMS), a
    sysadmin alone, and never a need. A failed read serves none: the needs are still the answer, and an item read
    later is still unread then.

    A failed read is logged at info, once until a read works again. The event service, whose outage it is, is
    where a warning would be reported, and the sysadmin's needs already say it cannot be read (check_events)."""
    if events is None or owners.asking() is None or not owners.reads_area(access_levels.INFORMS):
        return []
    recipient = who.strip().lower()
    try:
        found = informs.gather(events, recipient)
    except Exception as err:  # noqa: BLE001 - the needs are still the answer
        if not _informs_down.is_set():
            _informs_down.set()
            log.info("what informs a sysadmin could not be read, and is read again: %s: %s", type(err).__name__, err)
        try:
            found = informs.health(recipient)
        except Exception:  # noqa: BLE001 - the needs must still be served when storage fails too
            return []
    else:
        if _informs_down.is_set():
            _informs_down.clear()
            log.info("what informs a sysadmin is read again")
    return [{**item, "said": plain_words.stated(item["what"])} for item in found]


# The list as each person was last served it (served). Every open tab reads the list again after a change, so the
# reads that follow one change build it once. It is dropped by the kinds of change the console's read of it is on
# ("needs" and "config"), and by System health's (HEALTH_KINDS), whose part an admin's list holds.
_served_answers = kept.Answers()
SERVED_KINDS = ("needs", *HEALTH_KINDS)


def served(tasks: Any, events: Any = None) -> tuple[list[dict], list[dict]]:
    """What gather_both answers for the person asking, kept for them until a change of a kind in SERVED_KINDS, and
    for WATCH_SECONDS at most. An answer a failed read left a part out of is served and not kept, so the next read
    tries again (_unread). Like every kept answer with no time limit of its own, it is served only while the
    event stream was heard lately (kept.py). A change no event says, such as an issue nothing moved for long enough to
    be stuck, the watch tells with needs_changed, which drops it. The watch reads gather_both itself, never this."""
    who = owners.asking() or ""
    # The window of WATCH_SECONDS the read falls in: an answer built in an earlier one is never served.
    window = int(time.monotonic() // WATCH_SECONDS)
    answer = _served_answers.answer(
        ("needs", who, window),
        kept.audience(owners.asking_role(), who),
        functools.partial(_built, tasks, events),
        kinds=SERVED_KINDS,
    )
    if _health_seconds(answer[0]) <= 0:
        return gather_both(tasks, events)
    return answer


def _built(tasks: Any, events: Any) -> tuple[tuple[list[dict], list[dict]], bool]:
    """A build of the list as kept.Answers takes it: gather_both's answer, and whether every read it needs
    answered, so it may be kept."""
    unread: list[str] = []
    noted = _unread.set(unread)
    try:
        return gather_both(tasks, events), not unread
    finally:
        _unread.reset(noted)


class Read(BaseModel):
    # The items an Inbox showed: no more than it is served.
    keys: list[str] = Field(max_length=informs.NEWEST)


def register(app: FastAPI, operator: Callable[..., str], tasks: Any, events: Any = None) -> None:
    """Adds the routes. tasks: the Task API client; events: the event client, for the services' settings reports
    and what informs a sysadmin."""

    @app.get(
        "/v1/needs",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Lists everything that needs you now, and how many.",
                (
                    "what needs me",
                    "what is waiting on me",
                    "show what needs my attention",
                    "how many things need me",
                ),
            )
        ),
    )
    async def needs(who: str = Depends(operator)) -> dict:
        """Everything that needs the operator now, and how many: the one list the console's Needs you, its
        inbox and its counts are drawn from. `waiting` is apart from it: the work a system outside Muxxy holds,
        each item in a need's shape with `held_by`, the system's id. Nothing in it is asked of anyone, and it
        is not counted. `informs` is apart too: for a sysadmin, what happened that they should know, each with a
        link and no action, until they read it. It is not counted either. Like every list, it holds the person's
        own work (inbound.reads_every_goal), so a sysadmin's holds no other user's goal."""
        (found, held), told = await asyncio.gather(
            asyncio.to_thread(served, tasks, events), asyncio.to_thread(informing, events, who)
        )
        return {"needs": found, "count": len(found), "waiting": held, "informs": told}

    @app.post(
        "/v1/sysadmin/informs/read",
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "A sysadmin marks notices read by their keys, which no one says. Mark them read in the Inbox."
            )
        ),
    )
    def read_informs(body: Read, who: str = Depends(operator)) -> dict:
        """Marks these informing items read for the sysadmin asking, so they leave their Inbox. Only who they are
        served to may: the access table holds the route to access_levels.INFORMS, the rule `informing` serves by."""
        return {"read": informs.mark_read(who.strip().lower(), body.keys)}
