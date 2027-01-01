"""The planner's Postgres store: goals and issue links."""

import uuid
from collections.abc import Callable, Collection
from datetime import date, datetime
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, LiteralString, Protocol

import psycopg
from psycopg.rows import TupleRow, dict_row, tuple_row
from psycopg.types.json import Jsonb

from meta_harness import access_levels, auth, db, display, goal_repos, owners, sorting, work
from meta_harness.config import store as config_store
from meta_harness.planner import budget, link_changes
from meta_harness import errors

MODALITIES = {"fix", "feature", "new-system"}
# The modalities the planner runs today. new-system needs phases, which are not built.
BUILT_MODALITIES = {"fix", "feature"}
# The modalities whose goal starts with a plan an operator approves before any work (planning.py).
PLANNED_MODALITIES = {"feature"}
GOAL_STATUSES = {"reviewing", "planning", "active", "paused", "met", "stalled", "budget_exhausted", "canceled"}
# A goal in one of these has not ended: it still holds its issues, so an issue it holds is not offered to another
# goal, and a new goal may wait for it.
OPEN_GOAL_STATUSES = ("reviewing", "planning", "active", "paused", "stalled", "budget_exhausted")
# The statuses a goal works in: a move to one starts it, or starts it again.
WORKING_GOAL_STATUSES = ("reviewing", "planning", "active")
# An open goal that is not paused: Muxxy works on it now, or it waits for a person to unblock it.
RUNNING_GOAL_STATUSES = tuple(status for status in OPEN_GOAL_STATUSES if status != "paused")
GOAL_MOVES = {
    # A goal whose document is reviewed before it is planned (goal_types.REVIEW): once the review passes, or its
    # owner accepts the document as it is, it plans. A goal that stops after its review pauses there.
    "reviewing": {"planning", "paused", "canceled"},
    # A feature goal plans first: its planning task drafts issues, and an operator approves the plan.
    # A goal whose first plan has nothing to plan over (no open issue yet) goes back to not started (paused).
    "planning": {"active", "canceled", "paused"},
    # A planned goal that is under way may be planned again: its running tasks go on, and nothing new starts
    # until the new plan is approved.
    "active": {"paused", "met", "stalled", "budget_exhausted", "canceled", "planning"},
    # A goal paused in its review goes back to it (started).
    "paused": {"active", "planning", "reviewing", "met", "canceled"},
    "stalled": {"active", "met", "canceled", "planning"},
    # One with no approved plan is planned first when its budget is raised (started).
    "budget_exhausted": {"active", "canceled", "planning"},
    # An operator reopens a met or canceled goal, and the planner takes in its label's open issues again. One
    # with no approved plan is planned first (started).
    "met": {"active", "planning"},
    "canceled": {"active", "planning", "reviewing"},
}


# The stops that say whether a goal of a type with a merge stage merges (goal_types.MERGE, goal_types.BUILD), and the
# stop of one that only reviews, which never merges (goal_types.COMMENT).
MERGE_STOP, BUILD_STOP, COMMENT_STOP = "merge", "build", "comment"


def _merges_by_stop(goal: dict[str, Any]) -> bool:
    """Whether the goal's type merges by its stop, not its autonomy (goal_types.merges_by_stop)."""
    # goal_types imports this module: it is imported where it is used.
    from meta_harness.planner import goal_types

    return goal_types.merges_by_stop(goal_types.type_from(goal, goal_types.kept_in(goal)))


def started(goal: dict[str, Any]) -> str:
    """The status a goal starts in: reviewing while its stage is review, active once its plan is approved, planning
    until then (goal_types.started_status). Every start, resume, reopen and raised budget asks this, so no goal works
    without an approved plan, and none skips its review."""
    # goal_types imports this module: it is imported where it is used.
    from meta_harness.planner import goal_types

    return goal_types.started_status(goal)


GOAL_COLUMNS = (
    "id, created_by, statement, repos, label, modality, modality_source, latitude, auto_merge, max_usd, priority, "
    "status, created_at, updated_at, started_at, closed_at, title, max_parallel, plan_task_id, plan_approved_at, "
    "budget_mode, budget_overage_percent, spent_usd, budget_reached_usd, budget_resume_to, strict_issues, tracker, "
    "tracker_settings, planned, provenance, autonomy, plan_base_version, adversarial_review, acts_as, owner, "
    "create_epic, epic_ref, source, audience, repo_reasons, start_after, start_after_refs, watch, intake_at, "
    "budget_reached_month, sysadmin_stop_reason, pull_request, created_by_app"
)
# The goal's type, the stage it stops after, the stage it is in, and how the stage it stopped after ended. The store
# writes them and holds them on every goal row it reads, only goal_types reads them, and goal_types.give takes them off
# a row the planner serves.
TYPE_COLUMNS = ("goal_type", "stops_after", "stage", "stage_ending", "stage_open_findings")
# What a goal row holds: its columns and its type columns.
ROW_COLUMNS = f"{GOAL_COLUMNS}, {', '.join(TYPE_COLUMNS)}"
# Any stage: store.update changes the goal whatever its stage column holds.
ANY_STAGE = object()
# How much is done for a goal's tasks without asking. ask: the Task Manager asks before each of its own
# actions. standard: it takes the clear next steps itself, and a clean pull request waits for the operator.
# full: the same, and a clean pull request merges by itself (auto_merge).
AUTONOMY = ("ask", "standard", "full", "yolo")
# The levels at which a pull request that passed its checks and review is merged with nobody asked.
MERGES_ITSELF = ("full", "yolo")
# What holds an issue that has no repo of its own to work in (failures.HOLDS). Its link keeps the goal's first repo
# as a stand-in, which is no place to run it: only `place_link` lifts the hold, with a real repo.
NO_REPO = "no_repo"
# picked: an operator picked the issue for the goal by ref; false for one its label's sweep took in.
LINK_COLUMNS = (
    "ref, goal_id, repo, task_id, state, depends_on, refused_reason, picked, first_seen_at, last_seen_at, title, "
    "labels, dropped, "
    # The issue's size and what its sizing found, why it is held if it is, whether an operator ran it anyway, and
    # the issues an operator split it into.
    "size, sizing, held_reason, held_kind, held_system, run_anyway, split_into, content_hash, approved_hash, "
    # The kind of problem a hold for a plan's problem is for, or the held issue it waits on (plan_holds.py).
    "held_cause, "
    # Where the step a person takes is done, for an issue a plan left for a person (person_steps.py).
    "held_fix_at, "
    # What the planner last told the issue's tracker about its task (tracker_progress.py).
    "progress, "
    # The reason the planner last gave the issue's tracker for not starting it (tracker_replies.py).
    "replied, replied_hold, "
    # When an approved plan, or an operator after it, took the issue into the goal, and what the plan says it
    # waits on beside what its own text names.
    "planned_at, plan_depends_on, "
    # The issues its task starts without, by a person's choice on the plan, though its text may name them
    # (plan_waits.py).
    "starts_without, "
    # The status the issue is in and the one it needs first, while it waits for one, and what the goal's owner
    # chose for it (ready.py).
    "tracker_status, awaits_status, status_choice, "
    # Why the goal goes on without it (aside.py).
    "set_aside, "
    # The parts done before a person undid its split, which its task leaves as they are (undo_split.py).
    "split_undone, "
    # Why the planner chose the issue's repo (the label watch, label_watch.py).
    "repo_reason, "
    # The closing comment the issue's tracker took before it refused the close (closing.py).
    "closing_said, "
    # The repos a plan found the issue's code is not in (issue_repo.py), and the one its work is in when its goal cannot
    # add it (muxxy_devs.apart).
    "not_in_repos, held_repo, "
    # Since when nothing has moved the issue, when that was long enough to call it stuck, and when Muxxy planned it
    # again itself for that (stuck.py).
    "still_since, stuck_at, stuck_step_at"
)


class GoalError(errors.NotNow, ValueError):
    """A request the planner refuses as the goal stands. The message says why."""


class NoPlan(GoalError):
    """A goal was to start work with no approved plan. No goal does (docs/technical-design.md, "Creating a goal")."""


class Invalid(GoalError):
    """A goal that cannot be created as it was sent: the sender changes it."""

    answers_with = 422


class NotFound(errors.NotThere, LookupError):
    """No goal has that id, or it is not the caller's to see. `ref` is what was asked for; `says` is the answer
    when what is missing is something else, such as one of a goal's issues."""

    def __init__(self, ref: object = "", says: str = "no such goal") -> None:
        super().__init__(says)
        self.ref = ref


@dataclass
class NewGoal:
    statement: str
    repos: list[str]
    # None: the goal takes only the issues an operator adds by ref.
    label: str | None
    modality: str = "fix"
    auto_merge: bool = False
    max_usd: Decimal | None = None
    priority: int = 0
    # False: save the goal paused and never started, so it takes in no issue until its first resume.
    start: bool = True
    # The goal's short name. None: the planner's model writes one.
    title: str | None = None
    # The most of its tasks in flight at once. None: no limit of its own.
    max_parallel: int | None = None
    # What the budget does when it is reached, and how far past it a block goal may go (budget.py).
    budget_mode: str = budget.DEFAULT_MODE
    # Left out: Default overage for a new goal, on the Advanced settings, read as the goal is made.
    budget_overage_percent: int = field(default_factory=lambda: _default_overage())
    # True: a plan whose new task lacks acceptance checks, paths or a testable outcome cannot be approved
    # (draft_sizes.py).
    strict_issues: bool = False
    # The issue tracker the goal uses. None: GitHub, as before goals named one.
    tracker: str | None = None
    # What the goal tells that tracker besides its repos, such as its Jira project. None: nothing.
    tracker_settings: dict | None = None
    # Whether its runs' new files take a provenance header. None: config/provenance.json decides.
    provenance: bool | None = None
    # Whether its plan makes an epic for its tasks (epics.py). None: only for a goal with a specification.
    create_epic: bool | None = None
    # What the goal was created from, saved once: label names, a spec's name, an epic's key, "prompt",
    # "picked issues" or "assigned issues". Never the prompt's text. None: not known.
    source: list[str] | None = None
    # Who the goal is for. None: its owner. "sysadmin": a sysadmin goal, which only a sysadmin sees (owners.py).
    # Only Muxxy's own code sets it (health/goals.py, self_healing.py): no route takes it from a person.
    audience: str | None = None
    # Who owns the goal. None: who created it. `system` for a goal of Muxxy's own that a sysadmin started
    # (self_healing.py), whose creator is that sysadmin.
    owner: str | None = None
    # The goals this goal waits for. Set: it is created paused and never started, until they end.
    start_after: list[str] | None = None
    # The picked issues, as (ref, repo), that an awaited goal holds. Claimed once that goal ends.
    start_after_refs: list[tuple[str, str]] | None = None
    # The label watch, {"repos": [...], "since": "<time>", "stopped_at": null}. None: the goal watches nothing.
    watch: dict | None = None
    # The goal's type, the stage it stops after and the stage it starts in, as goal_types.for_new says. None:
    # goal_types works them out.
    goal_type: str | None = None
    stops_after: str | None = None
    stage: str | None = None
    # For a pull request goal (goal_types.PULL_REQUEST): the URL of the pull request it reviews and fixes.
    pull_request: str | None = None


def _default_overage() -> int:
    """Default overage for a new goal, on the Advanced settings: a new goal's allowed overage when it sets none."""
    from meta_harness.config import advanced

    return int(advanced.value("default_overage_percent"))


def check_budget(mode: str | None, overage_percent: int | None, max_usd: Any = None) -> None:
    """Refuses a budget no goal may have: an unknown or warn-only mode, a negative overage, or one above the
    most one goal may spend. Raises GoalError saying what to do."""
    if mode is not None and mode not in budget.MODES:
        raise Invalid(f"budget_mode {mode!r} is not one of {list(budget.MODES)}")
    if mode == "warn":
        raise Invalid(
            "`budget_mode` `warn` is not taken: every goal's budget stops its spending, so a goal cannot run on past "
            "it. Use block, and set a budget the work fits in"
        )
    ceiling = config_store.goal_spend_ceiling()
    if max_usd is not None and Decimal(str(max_usd)) > ceiling:
        raise Invalid(
            f"A budget of {display.money(max_usd)} is above the most one goal may spend, which is "
            f"{display.money(ceiling)}. Set a budget at or below that amount. If the goal needs more, raise 'The most one "
            "goal may spend' under Configuration, Task policy."
        )
    if overage_percent is not None and overage_percent < 0:
        raise Invalid("budget_overage_percent must be 0 or more")


def new_goal_id() -> str:
    return f"g-{uuid.uuid4().hex[:12]}"


def check_new(goal: NewGoal) -> None:
    """Refuses a goal no one may create, from its fields alone. `create` checks this, and the create route checks
    it before anything that costs money, such as a model's pick of the goal's repos. Raises Invalid."""
    if goal.modality not in MODALITIES:
        raise Invalid(f"modality {goal.modality!r} is not one of {sorted(MODALITIES)}")
    if goal.modality not in BUILT_MODALITIES:
        raise Invalid(f"the {goal.modality} modality needs phases, which are not built yet; use fix or feature")
    if goal.audience not in (None, owners.SYSADMIN):
        raise Invalid(f"audience {goal.audience!r} is not {owners.SYSADMIN!r}; leave it out for a person's goal")
    check_budget(goal.budget_mode, goal.budget_overage_percent, goal.max_usd)
    if goal.start_after and len(set(goal.start_after)) != len(goal.start_after):
        raise Invalid("start_after names a goal more than once")


def _check_works(conn: psycopg.Connection, owner: str, repos: list[str]) -> None:
    """Refuses a goal that holds a repo its owner may not (muxxy_devs.may_hold): at a save with repos, and at each
    move to work, so the goal of a person who is no longer a Muxxy dev never starts again. Raises GoalError."""
    from meta_harness.planner import muxxy_devs

    if not muxxy_devs.may_hold(conn, owner, repos):
        raise GoalError(muxxy_devs.NOT_YOURS.format(repo=muxxy_devs.own_repo()))


def _check_holder(conn: psycopg.Connection, owner: str, repos: list[str], held: list[str]) -> None:
    """Refuses repos the goal's owner may not hold: Muxxy's own, for an owner who is no Muxxy dev
    (planner/muxxy_devs.py), and a new repo that puts Muxxy's own beside another on a Muxxy dev's goal. held: the repos
    the goal has now. Raises GoalError."""
    from meta_harness.planner import muxxy_devs

    _check_works(conn, owner, repos)
    if why := muxxy_devs.why_not_together(owner, repos, held, conn):
        raise Invalid(why)


def create(conn: psycopg.Connection, created_by: str, goal: NewGoal) -> dict:
    check_new(goal)
    _check_holder(conn, (goal.owner or created_by).strip().lower(), list(goal.repos), [])
    goal_id = new_goal_id()
    waits_for = goal.start_after or None
    if waits_for and goal_id in waits_for:
        raise Invalid("a goal cannot start after itself")
    start = goal.start and not waits_for
    # Every goal is planned before any of its work: a started one begins in planning, or in reviewing when its
    # document is reviewed first (docs/technical-design.md, "Creating a goal"; started).
    kept = {"goal_type": goal.goal_type, "stops_after": goal.stops_after, "stage": goal.stage}
    status = started({**kept, "plan_approved_at": None}) if start else "paused"
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            f"INSERT INTO planner.goal (id, created_by, statement, repos, label, modality, modality_source, "
            f"auto_merge, max_usd, priority, status, started_at, title, max_parallel, budget_mode, "
            f"budget_overage_percent, strict_issues, tracker, tracker_settings, planned, provenance, owner, "
            f"create_epic, source, audience, start_after, start_after_refs, watch, goal_type, stops_after, "
            f"stage, pull_request, created_by_app) "
            f"VALUES (%s, %s, %s, %s, %s, %s, "
            f"'operator', %s, %s, %s, %s, CASE WHEN %s IN ('active', 'reviewing') THEN now() END, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, "
            f"%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
            f"RETURNING {ROW_COLUMNS}",
            (
                goal_id,
                created_by,
                goal.statement,
                goal.repos,
                goal.label,
                goal.modality,
                goal.auto_merge,
                goal.max_usd,
                goal.priority,
                status,
                status,
                goal.title,
                goal.max_parallel,
                goal.budget_mode,
                goal.budget_overage_percent,
                goal.strict_issues,
                goal.tracker,
                Jsonb(goal.tracker_settings) if goal.tracker_settings else None,
                True,
                goal.provenance,
                # The goal's owner is who created it, unless it names its own: only they see it (owners.py).
                (goal.owner or created_by).strip().lower(),
                goal.create_epic,
                goal.source,
                goal.audience,
                waits_for,
                Jsonb([{"ref": ref, "repo": repo} for ref, repo in goal.start_after_refs])
                if goal.start_after_refs
                else None,
                Jsonb(goal.watch) if goal.watch else None,
                goal.goal_type,
                goal.stops_after,
                goal.stage,
                goal.pull_request,
                work.from_app(created_by) or None,
            ),
        )
        return _goal(cur.fetchone())


def get(conn: psycopg.Connection, goal_id: str) -> dict:
    """The goal, for whoever is asking to read it (owners.may_read).

    Raises:
        NotFound: They may not read it. A goal a console user may not read is, to them, no goal at all.
    """
    found = get_all(conn, [goal_id])
    if goal_id not in found:
        raise NotFound(goal_id)
    return found[goal_id]


def get_all(conn: psycopg.Connection, goal_ids: list[str]) -> dict[str, dict]:
    """Those of these goals that whoever is asking may read (owners.may_read), by id, as `get` gives each."""
    with conn.cursor(row_factory=dict_row) as cur:
        # Whether the Muxxy devs share it comes in the same read, by the function the read rules use (owners.py).
        cur.execute(
            f"SELECT {ROW_COLUMNS}, {owners.TEAM_SQL} AS on_muxxy_team FROM planner.goal WHERE id = ANY(%s)",
            (goal_ids,),
        )
        rows = cur.fetchall()
    shared = {row["id"]: bool(row.pop("on_muxxy_team")) for row in rows}
    return {
        row["id"]: _goal(row)
        for row in rows
        if access_levels.at_least(owners.level(row, shared[row["id"]]), access_levels.READ)
    }


def get_to_change(conn: psycopg.Connection, goal_id: str) -> dict:
    """The goal, for whoever is asking to change it or anything of it: its fields, plan, issues or tasks. Every write
    that names a goal loads it here, since the row rules hold reads only (row_rules.py).

    Raises:
        NotFound: They may not read it.
        auth.NotAllowed: They may read it and not change it. The error says who can.
    """
    return held(conn, goal_id, access_levels.CHANGE)


def get_to_approve(conn: psycopg.Connection, goal_id: str) -> dict:
    """The goal, for whoever is asking to approve a change of it that waits for them: a pull request's merge, or a
    workflow change's push.

    Raises:
        NotFound: They may not read it.
        auth.NotAllowed: They may read it and not approve it. The error says who can.
    """
    return held(conn, goal_id, access_levels.APPROVE)


class Load(Protocol):
    """A route's load of a goal for whoever is asking (held): to read it, the default, or to change it or approve a
    change of it (access_levels.LEVELS). The planner's service gives one to each module with routes that name a
    goal."""

    def __call__(self, goal_id: str, wanted: str = access_levels.READ, /) -> dict: ...


def held(conn: psycopg.Connection, goal_id: str, wanted: str) -> dict:
    """The goal, for whoever is asking to do what they want with it (access_levels.LEVELS): get's read, then their
    level for it.

    Raises:
        NotFound: They may not read it.
        auth.NotAllowed: They read it, and their level is below the one wanted. The error says who can.
    """
    goal = get(conn, goal_id)
    return goal if wanted == access_levels.READ else held_to(goal, goal_id, wanted)


def held_to(row: dict | None, goal_id: str, wanted: str) -> dict:
    """The goal's row, when whoever is asking may do what they want with it: read, change, or approve a change of
    it (access_levels.LEVELS). A goal they may not read is refused as if it did not exist.

    Raises:
        NotFound: They may not read it.
        auth.NotAllowed: They read it, and their level is below the one wanted. The error says who can.
    """
    found = owners.level(row) if row is not None else access_levels.NONE
    if row is None or not access_levels.at_least(found, access_levels.READ):
        raise NotFound(goal_id)
    if not access_levels.at_least(found, wanted):
        raise auth.NotAllowed(*owners.why_not(row, wanted))
    return row


def _seen(where: str, params: list, mine: bool = False) -> tuple[str, list]:
    """A goal query's condition and its values, held to the goals whoever is asking may read: all of them for
    a service's own work, and for a console user the goals their role reads (owners.py), with every goal for a
    sysadmin while their work reads widely. mine: only the goals they may change."""
    found = owners.goal_row_clause(changes=mine)
    if found is None:
        return where, params
    held, values = found
    return (f"{where} AND {held}" if where else f"WHERE {held}"), [*params, *values]


def delete_canceled(conn: psycopg.Connection, owner: str, goal_ids: list[str]) -> tuple[list[str], dict[str, str]]:
    """Marks deleted each of the given goals that is canceled and the owner's. Returns the ids deleted, for an undo
    (goal_cleanup.py), and the reason for each id left."""
    who = owner.strip().lower()
    rows = conn.execute(
        "UPDATE planner.goal SET deleted_at = now() WHERE id = ANY(%s) AND status = 'canceled' AND owner = %s "
        "AND deleted_at IS NULL RETURNING id",
        (goal_ids, who),
    ).fetchall()
    deleted = {row[0] for row in rows}
    seen = {
        row[0]: row
        for row in conn.execute(
            "SELECT id, status, owner, deleted_at FROM planner.goal WHERE id = ANY(%s)", (goal_ids,)
        ).fetchall()
    }
    left: dict[str, str] = {}
    for goal_id in goal_ids:
        if goal_id in deleted:
            continue
        row = seen.get(goal_id)
        if row is None or row[2] != who:
            left[goal_id] = "there is no such goal of yours"
        elif row[3] is not None:
            left[goal_id] = "it is already deleted"
        else:
            left[goal_id] = f"only canceled goals can be deleted, and this one is {row[1]}"
    return [i for i in goal_ids if i in deleted], left


def restore(conn: psycopg.Connection, owner: str, goal_ids: list[str]) -> list[str]:
    """Brings back the owner's goals deleted by delete_canceled, and returns their ids."""
    rows = conn.execute(
        "UPDATE planner.goal SET deleted_at = NULL WHERE id = ANY(%s) AND owner = %s AND deleted_at IS NOT NULL "
        "RETURNING id",
        (goal_ids, owner.strip().lower()),
    ).fetchall()
    return [row[0] for row in rows]


_SHOWN_TITLE = "regexp_replace(btrim(statement), '\\s+', ' ', 'g')"
_STATUS_ORDER = (
    "CASE status "
    + " ".join(f"WHEN '{name}' THEN {n}" for n, name in enumerate([*OPEN_GOAL_STATUSES, "met", "canceled"]))
    + " END"
)
# The Goals page's columns SQL can order by, each with what it orders by. The title is the one the page shows
# (the title, else the statement cut to 80 characters, as the console's goalTitle does).
GOAL_SORTS: dict[str, sorting.Column] = {
    "title": (
        f"lower(CASE WHEN coalesce(title, '') <> '' THEN title WHEN length({_SHOWN_TITLE}) > 80 "
        f"THEN left({_SHOWN_TITLE}, 79) || '\u2026' ELSE {_SHOWN_TITLE} END)"
    ),
    "status": _STATUS_ORDER,
    "source": "modality",
    "label": "nullif(label, '')",
    "repos": "repos[1]",
    "created": "created_at",
    # Not a column of the page. A goal that has not started counts from when it was created.
    "started": "coalesce(started_at, created_at)",
}
# The columns the service orders, as their values are not stored: the owner's name, the cost and the budget used.
WORKED_OUT_SORTS = ("user", "cost", "budget")
GOAL_SORT_NAMES = (*GOAL_SORTS, *WORKED_OUT_SORTS)


def list_goals(conn: psycopg.Connection, statuses: list[str] | None = None) -> list[dict]:
    """Every goal, deleted ones too: the planner's own passes read them (a deleted goal's spend still counts)."""
    return page_goals(conn, statuses, limit=10_000, offset=0, deleted=True)[0]


def page_goals(
    conn: psycopg.Connection,
    statuses: list[str] | None,
    limit: int | None,
    offset: int,
    deleted: bool = False,
    mine: bool = False,
    sort: str | None = None,
    descending: bool = False,
    system_health: bool | None = None,
    keep: Callable[[dict], bool] | None = None,
    ids: list[str] | None = None,
    started: bool = False,
) -> tuple[list[dict], int]:
    """One page of goals, newest first, and how many match in all. limit None: every goal that matches. sort: one
    of GOAL_SORTS, ordering the whole list before the page is cut; the goals that tie, and a blank, keep newest first. A goal its owner deleted (goal_cleanup.py) is
    left out unless deleted is set. mine: only the goals whoever is asking may change (owners.may_change), as the
    Goals page's Only mine lists them; a sysadmin's list holds every user's goal without it. system_health: True
    keeps only System health goals (audience sysadmin), False leaves them out, None keeps both. keep: a filter SQL
    cannot make, such as a goal's type (goal_types.only). Every goal the other filters match is read and asked, and
    the page and the count are of the ones it keeps. ids: only these goals. started: only the goals that have
    started."""
    conditions = (["status = ANY(%s)"] if statuses else []) + ([] if deleted else ["deleted_at IS NULL"])
    values: list = [statuses] if statuses else []
    if system_health is not None:
        conditions.append("audience = %s" if system_health else "audience IS DISTINCT FROM %s")
        values.append(owners.SYSADMIN)
    if ids is not None:
        conditions.append("id = ANY(%s)")
        values.append(ids)
    if started:
        conditions.append("started_at IS NOT NULL")
    where, params = _seen(f"WHERE {' AND '.join(conditions)}" if conditions else "", values, mine)
    tie = "created_at DESC, id"
    order = sorting.order_by(GOAL_SORTS, sort, descending, tie) if sort in GOAL_SORTS else tie
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            f"SELECT {ROW_COLUMNS} FROM planner.goal {where} ORDER BY {order} LIMIT %s OFFSET %s",
            [*params, *((None, 0) if keep else (limit, offset))],
        )
        rows = [_goal(row) for row in cur.fetchall()]
        if keep:
            kept = [row for row in rows if keep(row)]
            return kept[offset:][:limit], len(kept)
        cur.execute(f"SELECT count(*) AS n FROM planner.goal {where}", params)
        return rows, cur.fetchone()["n"]


def search_goals(conn: psycopg.Connection, q: str, limit: int = 10) -> list[dict]:
    """Goals whose title, statement, label or id holds the text, newest first."""
    like = f"%{q}%"
    where, params = _seen(
        "WHERE (title ILIKE %s OR statement ILIKE %s OR label ILIKE %s OR id ILIKE %s) AND deleted_at IS NULL",
        [like, like, like, like],
    )
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            f"SELECT {ROW_COLUMNS} FROM planner.goal {where} ORDER BY created_at DESC LIMIT %s",
            [*params, limit],
        )
        return [_goal(row) for row in cur.fetchall()]


def update(
    conn: psycopg.Connection,
    goal_id: str,
    only_if: str | None = None,
    dropped: list[str] | None = None,
    stage_was: object = ANY_STAGE,
    kept_changed: dict[str, Any] | None = None,
    **fields: Any,
) -> tuple[dict, dict]:
    """Change title, statement, label, repos, auto_merge, priority, max_usd, budget_mode,
    budget_overage_percent, max_parallel, strict_issues, provenance, stops_after, stage, stage_ending,
    stage_open_findings, repo_reasons, sysadmin_stop_reason or status. Returns (goal, the fields that changed with their old values). The type's columns (TYPE_COLUMNS) are only goal_types' to read: what
    changed leaves them out, so goal_changed records no column only goal_types reads. kept_changed, when given, gets
    those of them that changed, with their old values.

    only_if: change nothing unless the goal's status is this one when its row is locked. stage_was: change nothing
    unless the goal's stage column holds this (None for none) when its row is locked, so two passes moving a goal's
    stage at once make one move (goal_types.advance).

    A goal with no label needs picked issues, ones an operator added by ref, so it still has issues to take
    in: a label goes to None, or a labelless goal's repos change, only when it holds one in its repos.
    Issues it made tasks for stay with it when its label or repos change; the next sweep lists by the new
    ones. An issue it holds with no task yet in a repo it no longer names is let go, so it never becomes a
    task there: its ref is added to dropped, when given. An issue held for its repo (NO_REPO) stays: the repo
    on its link is a stand-in, never where its work is, so it moves to the goal's first repo now, where the
    sweep finds it, and stays held (issue_repo.py places it).

    A goal's first move to active, or to reviewing (the first stage of a goal from a document), sets started_at, and the changes then hold started_at too, so the caller
    can tell a goal's first start, which sweeps at once, from a resume.
    """
    allowed = {"title", "statement", "label", "repos", "auto_merge", "priority", "max_usd", "max_parallel", "status"}
    allowed |= {
        "budget_mode",
        "budget_overage_percent",
        "strict_issues",
        "provenance",
        "autonomy",
        "stops_after",
        "stage",
        "stage_ending",
        "stage_open_findings",
        "repo_reasons",
        "start_after",
        "start_after_refs",
        "sysadmin_stop_reason",
    }
    if set(fields) - allowed:
        raise GoalError(f"a goal update takes only {sorted(allowed)}")
    if "autonomy" in fields and fields["autonomy"] not in AUTONOMY:
        raise GoalError(f"autonomy {fields['autonomy']!r} is not one of {', '.join(AUTONOMY)}")
    check_budget(fields.get("budget_mode"), fields.get("budget_overage_percent"), fields.get("max_usd"))
    if fields.get("start_after_refs") is not None:
        fields["start_after_refs"] = [(ref, repo) for ref, repo in fields["start_after_refs"]]
    if "start_after" in fields:
        fields["start_after"] = fields["start_after"] or None
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        cur.execute(f"SELECT {ROW_COLUMNS} FROM planner.goal WHERE id = %s FOR UPDATE", (goal_id,))
        row = held_to(cur.fetchone(), goal_id, access_levels.CHANGE)
        if only_if is not None and row["status"] != only_if:
            return _goal(row), {}
        if stage_was is not ANY_STAGE and row["stage"] != stage_was:
            return _goal(row), {}
        if "repos" in fields:
            _check_holder(conn, owners.owner_of(row), list(fields["repos"] or []), list(row["repos"] or []))
        # autonomy and auto_merge say one thing between them: full is auto_merge on. Whichever is sent sets
        # the other, so an older caller that only knows auto_merge still moves the goal between the levels.
        row["autonomy"] = autonomy_of(row)
        if _merges_by_stop(row):
            # A type with a merge stage merges by its stop, whatever its autonomy (goal_types.merging): a new stop sets
            # auto_merge, and an older caller's auto_merge moves the stop.
            if "stops_after" in fields:
                fields["auto_merge"] = fields["stops_after"] == MERGE_STOP
            elif "auto_merge" in fields and row.get("stops_after") == COMMENT_STOP:
                # One that only reviews keeps its stop: its task pushes nothing, so it never merges.
                fields["auto_merge"] = False
            elif "auto_merge" in fields:
                fields["stops_after"] = MERGE_STOP if fields["auto_merge"] else BUILD_STOP
            if fields.get("auto_merge") and not row["auto_merge"]:
                # pull_request_goal imports this module: it is imported where it is used.
                from meta_harness.planner import pull_request_goal

                pull_request_goal.refuse_merging(row)
        elif "autonomy" in fields:
            fields["auto_merge"] = fields["autonomy"] in MERGES_ITSELF
        elif "auto_merge" in fields:
            # Turning merging on keeps a yolo goal yolo; turning it off keeps a goal that asks asking.
            merging = "yolo" if row["autonomy"] == "yolo" else "full"
            fields["autonomy"] = (
                merging if fields["auto_merge"] else ("ask" if row["autonomy"] == "ask" else "standard")
            )
        if "status" in fields and fields["status"] != row["status"]:
            if fields["status"] not in GOAL_MOVES.get(row["status"], set()):
                raise GoalError(f"a {row['status']} goal cannot become {fields['status']}")
            if fields["status"] in WORKING_GOAL_STATUSES:
                _check_works(conn, owners.owner_of(row), list(fields.get("repos") or row["repos"] or []))
            if fields["status"] == "active" and not row["plan_approved_at"]:
                raise NoPlan(f"goal {goal_id} has no approved plan, so it cannot start work. Start it to plan it first")
        # A list column is compared as a read of the goal holds it (_lists), so clearing an empty one, or
        # sending the pairs it holds, changes nothing.
        was = {**row, **_lists(row)}
        changed = {k: was[k] for k, v in fields.items() if was[k] != (list(v or []) if k in LISTS else v)}
        if "repos" in changed and "repo_reasons" not in fields:
            # New repos make the old reasons wrong; a pick that sets both sends both.
            fields["repo_reasons"] = None
            if row["repo_reasons"] is not None:
                changed["repo_reasons"] = row["repo_reasons"]
        if "status" in changed and "sysadmin_stop_reason" not in fields and row["sysadmin_stop_reason"] is not None:
            # A sysadmin's stop holds only while the goal stays paused: any move from there, such as its owner's
            # resume, ends it (goal_moves.stop).
            fields["sysadmin_stop_reason"] = None
            changed["sysadmin_stop_reason"] = row["sysadmin_stop_reason"]
        if not changed:
            return _goal(row), {}
        repos_now = [name.lower() for name in fields.get("repos", row["repos"])]
        if ("label" in changed or "repos" in changed) and fields.get("label", row["label"]) is None:
            cur.execute(
                "SELECT 1 FROM planner.issue_link WHERE goal_id = %s AND picked "
                "AND (task_id IS NOT NULL OR lower(repo) = ANY(%s) OR held_kind = %s) LIMIT 1",
                (goal_id, repos_now, NO_REPO),
            )
            if cur.fetchone() is None:
                raise GoalError("a goal with no picked issues needs a label: pick its issues first")
        if "repos" in changed:
            cur.execute(
                "DELETE FROM planner.issue_link WHERE goal_id = %s AND task_id IS NULL "
                "AND NOT lower(repo) = ANY(%s) AND held_kind IS DISTINCT FROM %s RETURNING ref",
                (goal_id, repos_now, NO_REPO),
            )
            if dropped is not None:
                dropped.extend(r["ref"] for r in cur.fetchall())
            if fields["repos"]:
                cur.execute(
                    "UPDATE planner.issue_link SET repo = %s WHERE goal_id = %s AND task_id IS NULL "
                    "AND NOT lower(repo) = ANY(%s) AND held_kind = %s",
                    (goal_repos.item_repo(fields["repos"]), goal_id, repos_now, NO_REPO),
                )
        sets = [f"{k} = %s" for k in changed] + ["updated_at = now()"]
        values = [_stored(k, fields[k]) for k in changed]
        if "status" in changed and fields["status"] in ("active", "reviewing") and row["started_at"] is None:
            sets.append("started_at = now()")
            changed["started_at"] = None
        if fields.get("status") in {"met", "canceled"}:
            sets.append("closed_at = now()")
        elif fields.get("status") in ("active", "planning", "reviewing"):
            sets.append("closed_at = NULL")
        if fields.get("status") == "planning":
            # A goal reopened or started from before every goal was planned is planned now.
            sets.append("planned = true")
        if "status" in changed:
            # An issue's wait is counted while its goal works, so a goal that starts again starts the count again. What
            # was found stuck stays noted until something moves it (stuck.py).
            cur.execute("UPDATE planner.issue_link SET still_since = NULL WHERE goal_id = %s", (goal_id,))
        cur.execute(
            f"UPDATE planner.goal SET {', '.join(sets)} WHERE id = %s RETURNING {ROW_COLUMNS}",
            [*values, goal_id],
        )
        if kept_changed is not None:
            kept_changed.update({k: v for k, v in changed.items() if k in TYPE_COLUMNS})
        return _goal(cur.fetchone()), {k: v for k, v in changed.items() if k not in TYPE_COLUMNS}


def record_spend(
    conn: psycopg.Connection,
    goal_id: str,
    spent: Decimal,
    resume_to: Decimal | None,
    reached: Decimal | None = None,
    reached_month: date | None = None,
) -> None:
    """Save what a look at the goal's spend found: the spend, and the budget a resume would set. reached, when
    given, is the budget goal_budget_reached was just recorded for, and reached_month the month it was recorded
    in, for a goal whose budget is per month."""
    with conn.transaction():
        conn.execute(
            "UPDATE planner.goal SET spent_usd = %s, budget_resume_to = %s, "
            "budget_reached_usd = COALESCE(%s, budget_reached_usd), "
            "budget_reached_month = COALESCE(%s, budget_reached_month) WHERE id = %s",
            (spent, resume_to, reached, reached_month, goal_id),
        )


def untitled(conn: psycopg.Connection) -> list[dict]:
    """Every goal with no title yet, oldest first."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(f"SELECT {ROW_COLUMNS} FROM planner.goal WHERE title IS NULL ORDER BY created_at")
        return [_goal(row) for row in cur.fetchall()]


def set_title(conn: psycopg.Connection, goal_id: str, title: str) -> bool:
    """Give a goal the title a model wrote, unless it has one by now. Returns whether it was set."""
    with conn.transaction():
        updated = conn.execute(
            "UPDATE planner.goal SET title = %s, updated_at = now() WHERE id = %s AND title IS NULL", (title, goal_id)
        )
        return updated.rowcount == 1


def set_watch(conn: psycopg.Connection, goal_id: str, watch: dict | None) -> None:
    """Save a goal's label watch, or clear it with None."""
    with conn.transaction():
        conn.execute(
            "UPDATE planner.goal SET watch = %s, updated_at = now() WHERE id = %s",
            (Jsonb(watch) if watch is not None else None, goal_id),
        )


def set_intake(conn: psycopg.Connection, goal_id: str, at: datetime | None) -> None:
    """Save when a goal's open intake started, or clear it with None."""
    with conn.transaction():
        conn.execute("UPDATE planner.goal SET intake_at = %s, updated_at = now() WHERE id = %s", (at, goal_id))


def watching_goals(conn: psycopg.Connection) -> list[dict]:
    """The open goals whose watch is on (it has no stopped_at), the oldest watch first."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            f"SELECT {ROW_COLUMNS} FROM planner.goal WHERE watch IS NOT NULL AND status = ANY(%s) "
            f"AND (watch->>'stopped_at') IS NULL ORDER BY watch->>'since', id",
            (list(OPEN_GOAL_STATUSES),),
        )
        return [_goal(row) for row in cur.fetchall()]


def link(conn: psycopg.Connection, ref: str) -> dict | None:
    return links_of(conn, [ref]).get(ref)


def links_of(conn: psycopg.Connection, refs: list[str]) -> dict[str, dict]:
    """The link of each of these issues that a goal has or had, by its ref."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(f"SELECT {LINK_COLUMNS} FROM planner.issue_link WHERE ref = ANY(%s)", (refs,))
        return {row["ref"]: _link(row) for row in cur.fetchall()}


# The most characters of a goal's statement that name it while it has no title, "…" included.
GOAL_NAME_LONGEST = 80


def goal_title(title: str | None, statement: str) -> str:
    """How a page names a goal: its title, or the start of its statement while it has none, its spaces and line
    breaks run together, as the console names it (console/src/api.ts goalTitle)."""
    if title:
        return title
    text = " ".join((statement or "").split())
    return f"{text[: GOAL_NAME_LONGEST - 1]}…" if len(text) > GOAL_NAME_LONGEST else text


# An issue is one goal's at a time, whoever owns the goal, and the row rules hide another person's goal and its
# issues from whoever is asking. So the look for the goal that holds an issue, and the move of an issue from a goal
# that has ended, read every user's rows. What the person is told of that goal is `owners.named_goal`'s to say.
HOLDS = work.Work.for_deployment("which goal holds an issue")


def holding(conn: psycopg.Connection, refs: list[str], ended: bool = False) -> dict[str, dict[str, Any]]:
    """For each ref a goal holds (an open goal; an ended one too when `ended`), whoever owns the goal, that goal's
    id and title. One the asker may not see has no title, and is named as owners.named_goal names it: `system`, or
    "" for another person's. With `ended`, each also says `system_health` (a System health goal) and `another`
    (another person's goal), so a reader can word those cases."""
    if not refs:
        return {}
    with db.step_as(conn, HOLDS):
        rows = conn.execute(
            "SELECT l.ref, l.goal_id, g.audience, g.owner, g.created_by, g.title, g.statement "
            "FROM planner.issue_link l JOIN planner.goal g ON g.id = l.goal_id "
            "WHERE l.ref = ANY(%s) AND g.status = ANY(%s) AND NOT l.dropped",
            (refs, sorted(GOAL_STATUSES) if ended else list(OPEN_GOAL_STATUSES)),
        ).fetchall()
    found = {}
    for ref, goal_id, audience, owner, created_by, title, statement in rows:
        named = owners.named_goal({"id": goal_id, "audience": audience, "owner": owner, "created_by": created_by})
        found[ref] = {"id": named, "title": goal_title(title, statement) if named == goal_id else ""}
        if ended:
            found[ref] |= {"system_health": audience == owners.SYSADMIN, "another": named == ""}
    return found


def holders(conn: psycopg.Connection, refs: list[str]) -> dict[str, str]:
    """For each ref an open goal holds, that goal's id: `system` for a sysadmin goal the asker may not see, and ""
    for another person's."""
    return {ref: goal["id"] for ref, goal in holding(conn, refs).items()}


# How a sentence names a goal of a person other than the one who reads it.
ANOTHERS = "another person's goal"


def _holder(conn: psycopg.Connection, ref: str) -> dict[str, Any] | None:
    """The issue's link, locked, with the goal that has it: the goal's id, status, and who may see it. None for an
    issue no goal has. Read inside a step as HOLDS."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "SELECT g.id, g.status, g.audience, g.owner, g.created_by, l.dropped, l.task_id "
            "FROM planner.issue_link l JOIN planner.goal g ON g.id = l.goal_id WHERE l.ref = %s FOR UPDATE OF l",
            (ref,),
        )
        return cur.fetchone()


def _holds(row: dict[str, Any]) -> bool:
    """Whether the goal an issue's link names still holds the issue: it is open, and has not let the issue go."""
    return not row["dropped"] and row["status"] in OPEN_GOAL_STATUSES


def _said_goal(row: dict[str, Any]) -> tuple[str, str]:
    """The goal in a sentence for whoever is asking, and the clause that gives its status: `goal g-1` and `, which is
    paused`. One they may not see is told by whose it is, with no status."""
    named = owners.named_goal(row)
    if named == row["id"]:
        return f"goal {named}", f", which is {row['status']}"
    return ("a System health goal" if named == owners.SYSTEM else ANOTHERS), ""


def _refused(ref: str, row: dict[str, Any]) -> str:
    """Why an issue an open goal holds is not another goal's to take, and what to do."""
    goal, status = _said_goal(row)
    if status:
        return f"{ref} belongs to {goal}{status}. Remove it from that goal first, or leave it out"
    return f"{ref} belongs to {goal}. Leave it out until that goal ends"


def links(conn: psycopg.Connection, goal_id: str) -> list[dict]:
    """The issues the goal holds, oldest first. One an operator removed from the goal is not among them."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            f"SELECT {LINK_COLUMNS}, "
            "(EXISTS (SELECT 1 FROM planner.filing WHERE filing.ref = issue_link.ref) "
            "OR EXISTS (SELECT 1 FROM planner.base_fix WHERE base_fix.ref = issue_link.ref)) AS self_filed "
            "FROM planner.issue_link WHERE goal_id = %s AND NOT dropped ORDER BY first_seen_at",
            (goal_id,),
        )
        return [_link(row) for row in cur.fetchall()]


def removed_links(conn: psycopg.Connection, goal_id: str) -> list[dict[str, Any]]:
    """The issues removed from the goal, by an operator or by its plan, newest first: its label does not bring
    them back, and adding one back (add_refs) holds it again. Each with its ref, title and repo."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "SELECT ref, title, repo, last_seen_at AS removed_at FROM planner.issue_link "
            "WHERE goal_id = %s AND dropped ORDER BY last_seen_at DESC",
            (goal_id,),
        )
        return cur.fetchall()


def dropped_refs(conn: psycopg.Connection, goal_id: str) -> set[str]:
    """The refs of the issues removed from the goal (removed_links)."""
    return {row["ref"] for row in removed_links(conn, goal_id)}


def gone_refs(conn: psycopg.Connection, goal_id: str) -> set[str]:
    """The issues that left the goal, which a plan that still waits no longer decides on (plans.left): removed from
    the goal, or closed in their tracker before any task worked on them."""
    rows = conn.execute(
        "SELECT ref FROM planner.issue_link WHERE goal_id = %s AND (dropped OR (state = 'closed' AND task_id IS NULL))",
        (goal_id,),
    ).fetchall()
    return {ref for (ref,) in rows}


def save_link(
    conn: psycopg.Connection,
    ref: str,
    goal_id: str,
    repo: str,
    state: str,
    depends_on: list[str],
    task_id: str | None = None,
    refused_reason: str | None = None,
    title: str | None = None,
    labels: list[str] | None = None,
    changed: list[link_changes.Change] | None = None,
) -> None:
    """Links the issue to the goal, or saves what the tracker says of one linked already. changed: as `add_refs` takes
    it."""
    with conn.transaction(), link_changes.noting(conn, ref, changed):
        conn.execute(
            "INSERT INTO planner.issue_link "
            "(ref, goal_id, repo, task_id, state, depends_on, refused_reason, title, labels) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (ref) DO UPDATE SET "
            "task_id = COALESCE(EXCLUDED.task_id, planner.issue_link.task_id), state = EXCLUDED.state, "
            "depends_on = EXCLUDED.depends_on, refused_reason = EXCLUDED.refused_reason, "
            "title = COALESCE(EXCLUDED.title, planner.issue_link.title), "
            "labels = COALESCE(EXCLUDED.labels, planner.issue_link.labels), last_seen_at = now()",
            (ref, goal_id, repo, task_id, state, depends_on, refused_reason, title, labels),
        )


def set_link_title(conn: psycopg.Connection, ref: str, title: str) -> None:
    """The issue's title as the tracker has it now, for the goal's board."""
    with conn.transaction():
        conn.execute("UPDATE planner.issue_link SET title = %s WHERE ref = %s", (title, ref))


def set_link_labels(conn: psycopg.Connection, ref: str, labels: list[str]) -> None:
    """The issue's labels as the tracker has them now, for costs by label."""
    with conn.transaction():
        conn.execute("UPDATE planner.issue_link SET labels = %s WHERE ref = %s", (labels, ref))


def save_pull_request_end(conn: psycopg.Connection, task_id: str, pr_url: str, outcome: str) -> None:
    """Note that a sweep recorded the end of the task's pull request at pr_url: merged, or closed without merging.
    Kept by the pull request: a task reopened or started over has a second one, whose end is its own."""
    with conn.transaction():
        conn.execute(
            "INSERT INTO planner.ended_pull_request (pr_url, task_id, outcome) VALUES (%s, %s, %s) "
            "ON CONFLICT DO NOTHING",
            (pr_url, task_id, outcome),
        )


def merged_pull_requests(conn: psycopg.Connection, held: dict[str, str]) -> set[str]:
    """Which of these tasks, each given with the pull request it holds now, have that pull request's merge recorded
    (save_pull_request_end)."""
    rows = conn.execute(
        "SELECT e.task_id FROM planner.ended_pull_request e "
        "JOIN unnest(%s::text[], %s::text[]) AS held(task_id, pr_url) "
        "ON held.task_id = e.task_id AND held.pr_url = e.pr_url WHERE e.outcome = 'merged'",
        (list(held), list(held.values())),
    ).fetchall()
    return {row[0] for row in rows}


def merges_found_since(conn: psycopg.Connection, at: datetime) -> list[str]:
    """The tasks with a pull request whose merge was recorded after this moment (save_pull_request_end)."""
    rows = conn.execute(
        "SELECT DISTINCT task_id FROM planner.ended_pull_request WHERE outcome = 'merged' AND recorded_at > %s", (at,)
    ).fetchall()
    return [row[0] for row in rows]


def ended_pull_requests(conn: psycopg.Connection, held: dict[str, str]) -> set[str]:
    """Which of these tasks, each given with the pull request it holds now, have that pull request's end recorded."""
    return set(pull_request_ends(conn, held))


def pull_request_ends(conn: psycopg.Connection, held: dict[str, str]) -> dict[str, str]:
    """How the pull request of each of these tasks ended, `merged` or `closed`, for those whose end is recorded. Each
    task is given with the pull request it holds now. One read, so an end recorded meanwhile is never half seen.

    An end recorded before ends were kept by pull request (pull_request_end) names no pull request. It still counts
    for a task with no end kept by pull request, as it did: planner migration 0104 kept by pull request every such
    end whose events name it."""
    task_ids, urls = list(held), list(held.values())
    rows = conn.execute(
        "SELECT e.task_id, e.outcome FROM planner.ended_pull_request e "
        "JOIN unnest(%s::text[], %s::text[]) AS held(task_id, pr_url) "
        "ON held.task_id = e.task_id AND held.pr_url = e.pr_url "
        "UNION SELECT o.task_id, o.outcome FROM planner.pull_request_end o WHERE o.task_id = ANY(%s) "
        "AND NOT EXISTS (SELECT 1 FROM planner.ended_pull_request e WHERE e.task_id = o.task_id)",
        (task_ids, urls, task_ids),
    ).fetchall()
    return dict(rows)


def task_labels(conn: psycopg.Connection) -> dict[str, list[str]]:
    """For each task made from an issue, that issue's labels. A link stored before the planner kept labels
    has its goal's label in their place, the one label it is sure the issue carried."""
    rows = conn.execute(
        "SELECT l.task_id, COALESCE(l.labels, CASE WHEN g.label IS NULL THEN '{}'::text[] ELSE ARRAY[g.label] END) "
        "FROM planner.issue_link l JOIN planner.goal g ON g.id = l.goal_id WHERE l.task_id IS NOT NULL"
    ).fetchall()
    return {task_id: list(labels) for task_id, labels in rows}


def add_refs(
    conn: psycopg.Connection,
    goal_id: str,
    refs: list[tuple[str, str]],
    said: list[str] | None = None,
    picked: bool = True,
    changed: list[link_changes.Change] | None = None,
) -> list[str]:
    """Hold these (ref, repo) pairs for the goal, for its sweep to take in. Returns the refs it now holds that
    it did not. A goal that has ended holds nothing, so its issue moves to this goal, as a plan's does
    (_plan_row). A ref an open goal holds is refused, naming that goal; with `said` given, it is left out
    instead, and `said` gets a sentence for each issue left out or moved, for the person who added them.
    `picked` is False for issues a label watch takes in, so no operator is taken to have read them. `changed` gets what
    this changed of each issue's link, for the caller to record once it is saved (link_changes.record). Every function
    here that takes it adds to it the same way."""
    if picked:
        from meta_harness.planner import muxxy_devs

        muxxy_devs.check_reader(conn, goal_id)
    added = []
    # In the caller's transaction: a save that fails leaves an ended goal its record of the issue.
    with db.step_as(conn, HOLDS):
        for ref, repo in refs:
            with link_changes.noting(conn, ref, changed):
                if _add_ref(conn, goal_id, ref, repo, said, picked):
                    added.append(ref)
    return added


# How many times one issue is looked at and taken, when other goals' saves take it and let it go meanwhile.
TAKE_TRIES = 5


def _add_ref(conn: psycopg.Connection, goal_id: str, ref: str, repo: str, said: list[str] | None, picked: bool) -> bool:
    """Holds one issue for the goal (add_refs). Returns whether the goal now holds it and did not before."""
    for _ in range(TAKE_TRIES):
        row = _holder(conn, ref)
        if row and row["id"] != goal_id:
            if _holds(row):
                if said is None:
                    raise GoalError(_refused(ref, row))
                goal, status = _said_goal(row)
                said.append(f"{ref} was left out: {goal}{status}{',' if status else ''} has it.")
                return False
            if not row["dropped"] and said is not None:
                said.append(f"{ref} moved here from {''.join(_said_goal(row))}.")
            # Another goal removed it or has ended: that goal's mark goes, and this goal takes the issue as new.
            move_link(conn, ref, goal_id)
            row = None
        if row and row["dropped"]:
            # This goal removed it, and the operator has added it back: it is held again, with no task.
            conn.execute(
                # The plan's decision to leave it out no longer stands: it is planned again before it runs.
                "UPDATE planner.issue_link SET dropped = false, picked = %s, task_id = NULL, planned_at = NULL, "
                "approved_hash = CASE WHEN %s THEN NULL ELSE approved_hash END, "
                "starts_without = '{}', "
                "refused_reason = NULL, state = 'open', "
                "held_reason = CASE WHEN held_kind = 'person' THEN NULL ELSE held_reason END, "
                "held_fix_at = NULL, held_kind = NULLIF(held_kind, 'person') WHERE ref = %s",
                (picked, picked, ref),
            )
            return True
        if row:
            if picked:
                # Its label swept it in first; the operator has now picked it too.
                conn.execute("UPDATE planner.issue_link SET picked = true, approved_hash = NULL WHERE ref = %s", (ref,))
            return False
        made = conn.execute(
            "INSERT INTO planner.issue_link (ref, goal_id, repo, state, depends_on, picked) "
            "VALUES (%s, %s, %s, 'open', '{}', %s) ON CONFLICT (ref) DO NOTHING",
            (ref, goal_id, repo, picked),
        )
        if made.rowcount:
            return True
        # Another goal's save took the issue after the look above: look again, and say whose it is.
    raise GoalError(f"{ref} is being taken by another goal just now. Try again")


def reopen_link(
    conn: psycopg.Connection, goal_id: str, ref: str, changed: list[link_changes.Change] | None = None
) -> bool:
    """The goal's closed issue was opened again: its link goes back to open and loses the plan's decision and
    its task, so a plan decides on it again and the task service makes its closed task over once the plan keeps
    it (sweep.new_task). Returns False, changing nothing, unless the goal holds the issue as closed.

    A hold for its repo (NO_REPO) stays: a reopen gives the issue no repo, and its link's repo is a stand-in that
    only `place_link` replaces. Any other hold goes, since the plan decides on the issue again.

    Its follow-ups are looked at again when it next closes, for the pull requests merged from now on: those of the
    pull request that closed it were looked at already (follow_ups.py). A link whose follow-ups were not looked at
    yet keeps its time, so they still are."""
    with conn.transaction(), link_changes.noting(conn, ref, changed):
        done = conn.execute(
            "UPDATE planner.issue_link SET state = 'open', task_id = NULL, planned_at = NULL, plan_depends_on = '{}', "
            "starts_without = '{}', refused_reason = NULL, held_reason = CASE WHEN held_kind = %s THEN held_reason END, "
            "held_kind = CASE WHEN held_kind = %s THEN held_kind END, held_system = NULL, held_fix_at = NULL, "
            "follow_ups_since = CASE WHEN follow_ups_ref IS NULL THEN follow_ups_since ELSE now() END, "
            "follow_ups_ref = NULL, "
            "last_seen_at = now() WHERE ref = %s AND goal_id = %s AND state = 'closed' AND NOT dropped",
            (NO_REPO, NO_REPO, ref, goal_id),
        )
        return done.rowcount > 0


def drop_ref(conn: psycopg.Connection, goal_id: str, ref: str) -> str | None:
    """Remove an issue from the goal: it is the goal's no longer, with or without a task. The row stays,
    marked dropped, so the goal's label does not sweep the issue back in. Returns the issue's task, if it
    had one, for the caller to end. Raises NotFound for an issue the goal does not hold."""
    with conn.transaction():
        row = conn.execute(
            "SELECT task_id FROM planner.issue_link WHERE ref = %s AND goal_id = %s AND NOT dropped FOR UPDATE",
            (ref, goal_id),
        ).fetchone()
        if row is None:
            raise NotFound(ref, f"{ref} is not one of this goal's issues. Reload the page to see the issues it has")
        mark_removed(conn, goal_id, [ref])
        return row[0]


def mark_removed(conn: psycopg.Connection, goal_id: str, refs: list[str]) -> None:
    """Marks the goal's links for refs removed, in the caller's transaction: the one write that takes issues out
    of a goal (planner/membership.py). The rows stay, so the goal's label does not sweep the issues back in."""
    conn.execute(
        "UPDATE planner.issue_link SET dropped = true, still_since = NULL, stuck_at = NULL, stuck_step_at = NULL, "
        "last_seen_at = now() WHERE goal_id = %s AND ref = ANY(%s)",
        (goal_id, refs),
    )


# Which links move_link may take from the goal that has them.
_MOVABLE: dict[str, LiteralString] = {
    "any": "",
    "ended": " AND goal_id IN (SELECT id FROM planner.goal WHERE NOT (status = ANY(%(open)s)))",
    "dropped": " AND dropped",
}


def move_link(conn: psycopg.Connection, ref: str, taker: str | None = None, only: str = "any") -> bool:
    """Delete another goal's link of an issue so a new goal can take it, and record that the goal lost it
    (planner.issue_moved) in the same transaction. The only place that deletes another goal's link. taker: the goal
    that takes the issue; its own link stays. only: `ended` for a link whose goal has ended, `dropped` for one the
    goal removed, `any` for a link the caller has already judged. Returns whether a link was taken.
    Which goal has the issue now is not stored: it is read from issue_link."""
    with conn.transaction():
        taken = conn.execute(
            "WITH gone AS (DELETE FROM planner.issue_link WHERE ref = %(ref)s AND goal_id IS DISTINCT FROM %(taker)s"
            + _MOVABLE[only]
            + " RETURNING goal_id, ref, title, repo) "
            + "INSERT INTO planner.issue_moved (goal_id, ref, title, repo) "
            "SELECT goal_id, ref, COALESCE(title, ''), COALESCE(repo, '') FROM gone "
            "ON CONFLICT (goal_id, ref) DO UPDATE SET moved_at = now(), title = EXCLUDED.title, repo = EXCLUDED.repo",
            {"ref": ref, "taker": taker, "open": list(OPEN_GOAL_STATUSES)},
        )
        return taken.rowcount > 0


def release_from_ended_goal(conn: psycopg.Connection, ref: str) -> bool:
    """Delete an issue's link when the goal that holds it has ended (met or canceled), so another goal takes the
    issue as one it has not seen. Returns whether it was released; a link an open goal holds stays."""
    return move_link(conn, ref, only="ended")


def forget_link(conn: psycopg.Connection, ref: str) -> None:
    """Delete the mark a goal left on an issue it removed, when another goal takes the issue."""
    move_link(conn, ref, only="dropped")


def moved_from(conn: psycopg.Connection, goal_id: str) -> list[dict[str, Any]]:
    """The issues other goals took from this goal, newest first, each with its ref, title, repo and moved_at and
    the goal that has it now (`holder`: id and title, null when no goal has it). An issue this goal holds again
    is left out. The holder is read from issue_link each time, ended goals included."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "SELECT m.ref, m.title, m.repo, m.moved_at FROM planner.issue_moved m WHERE m.goal_id = %s "
            "AND NOT EXISTS (SELECT 1 FROM planner.issue_link l WHERE l.ref = m.ref AND l.goal_id = m.goal_id "
            "AND NOT l.dropped) ORDER BY m.moved_at DESC",
            (goal_id,),
        )
        moved = cur.fetchall()
    held = holding(conn, [row["ref"] for row in moved], ended=True)
    return [{**row, "holder": held.get(row["ref"])} for row in moved]


def save_sizing(
    conn: psycopg.Connection,
    ref: str,
    goal_id: str,
    repo: str,
    depends_on: list[str],
    size: str,
    sizing: dict[str, Any],
    title: str | None = None,
    labels: list[str] | None = None,
    changed: list[link_changes.Change] | None = None,
) -> bool:
    """Record the size the planner gave an open issue, holding the link for the goal if it held none yet. A
    refusal from before it was sized is cleared: a sized issue is held or run, never refused. Returns False,
    recording nothing, when the link is another goal's or was removed: two goals' sweeps may first see one
    issue at once, and an operator may remove it while the sweep waits on its sizing. It also returns False
    when the goal no longer names the issue's repo: an operator may remove the repo while the sweep waits, and
    its taskless links go with it. The goal's row is locked first, so a repo change waits for this, or this
    sees the change."""
    with conn.transaction():
        goal = conn.execute("SELECT repos FROM planner.goal WHERE id = %s FOR SHARE", (goal_id,)).fetchone()
        if goal is None or repo.lower() not in {name.lower() for name in goal[0]}:
            return False
        with link_changes.noting(conn, ref, changed):
            saved = conn.execute(
                "INSERT INTO planner.issue_link (ref, goal_id, repo, state, depends_on, title, labels, size, sizing) "
                "VALUES (%s, %s, %s, 'open', %s, %s, %s, %s, %s) ON CONFLICT (ref) DO UPDATE SET size = EXCLUDED.size, "
                "sizing = EXCLUDED.sizing, depends_on = EXCLUDED.depends_on, refused_reason = NULL, "
                "title = COALESCE(EXCLUDED.title, planner.issue_link.title), "
                "labels = COALESCE(EXCLUDED.labels, planner.issue_link.labels), last_seen_at = now() "
                "WHERE planner.issue_link.goal_id = EXCLUDED.goal_id AND NOT planner.issue_link.dropped",
                (ref, goal_id, repo, depends_on, title, labels, size, Jsonb(sizing)),
            )
        return saved.rowcount == 1


def set_link_progress(conn: psycopg.Connection, ref: str, progress: str) -> None:
    """Note what the issue's tracker was last told about its task."""
    conn.execute("UPDATE planner.issue_link SET progress = %s WHERE ref = %s", (progress, ref))


def set_link_repo_reason(conn: psycopg.Connection, ref: str, reason: str | None) -> None:
    """Note why the planner chose the issue's repo."""
    conn.execute("UPDATE planner.issue_link SET repo_reason = %s WHERE ref = %s", (reason, ref))


def place_link(
    conn: psycopg.Connection,
    goal_id: str,
    ref: str,
    repo: str,
    reason: str | None,
    changed: list[link_changes.Change] | None = None,
) -> bool:
    """Give an issue the goal holds for its repo (NO_REPO) the repo its work is done in, with why the planner
    chose it when it did, and let it go on. The one way that hold lifts: the label watch calls it with a repo the
    owner can push to, and the sweep with the goal's repo the issue's text names. Returns False, changing nothing,
    unless the goal holds the issue open, with no task, for its repo."""
    with conn.transaction(), link_changes.noting(conn, ref, changed):
        done = conn.execute(
            "UPDATE planner.issue_link SET repo = %s, repo_reason = %s, held_reason = NULL, held_kind = NULL, "
            "held_system = NULL, held_repo = NULL WHERE ref = %s AND goal_id = %s AND state = 'open' "
            "AND task_id IS NULL AND NOT dropped AND held_kind = %s AND split_into IS NULL",
            (repo, reason, ref, goal_id, NO_REPO),
        )
        return done.rowcount > 0


def hold_for_repo(
    conn: psycopg.Connection,
    goal_id: str,
    ref: str,
    repo: str,
    reason: str,
    not_in: list[str],
    changed: list[link_changes.Change] | None = None,
) -> bool:
    """Hold an issue for its repo (NO_REPO) because a plan found its code is in none of the goal's repos
    (issue_repo.py). It is the goal's from now on, as an issue a plan leaves for a person is (plan_for_person):
    one a label has not swept in yet gets its link here, with `repo` as a stand-in. not_in: the repos the plan
    read, added to the ones an earlier plan ruled out, so the issue is placed in none of them again. No plan
    covers it from here on, an earlier one that kept it included (planned_at is cleared, plan_covers), so it
    runs only once a plan made after it has a repo keeps it. Returns False,
    changing nothing, for an issue whose task is under way, one that closed and one that was split.

    Raises:
        GoalError: Another open goal holds the issue.
    """
    with conn.transaction(), link_changes.noting(conn, ref, changed), conn.cursor(row_factory=dict_row) as cur:
        if _plan_row(cur, goal_id, ref, repo) is None:
            return False
        cur.execute(
            "UPDATE planner.issue_link SET held_reason = %s, held_kind = %s, held_system = NULL, held_fix_at = NULL, "
            "held_repo = NULL, planned_at = NULL, run_anyway = false, dropped = false, last_seen_at = now(), "
            "not_in_repos = ARRAY(SELECT DISTINCT "
            "lower(name) FROM unnest(coalesce(not_in_repos, '{}') || %s::text[]) AS name ORDER BY 1) "
            "WHERE ref = %s AND goal_id = %s AND state = 'open' AND split_into IS NULL",
            (reason, NO_REPO, list(not_in), ref, goal_id),
        )
        return cur.rowcount > 0


def repos_of_earlier(conn: psycopg.Connection, prefix: str, titles: int = 3) -> list[dict]:
    """Where the earlier issues whose ref starts with `prefix` did their work, as the asker may read them: each
    repo with how many of those issues became a task there and the titles of its latest, most issues first.
    An issue with no task says nothing of where its work belongs, so it is not counted."""
    rows = conn.execute(
        "SELECT repo, count(*), (array_agg(title ORDER BY last_seen_at DESC) FILTER (WHERE title IS NOT NULL))[1:%s] "
        "FROM planner.issue_link WHERE starts_with(ref, %s) AND task_id IS NOT NULL AND NOT dropped AND repo <> '' "
        "GROUP BY repo ORDER BY count(*) DESC, repo",
        (titles, prefix),
    ).fetchall()
    return [{"repo": repo, "issues": count, "latest_titles": list(latest or [])} for repo, count, latest in rows]


def set_link_replied(conn: psycopg.Connection, ref: str, reason: str, hold: str = "") -> None:
    """Note the reason the issue's tracker was last given for the issue not being started, and the kind of hold it was
    given for, "" when nothing held the issue."""
    conn.execute(
        "UPDATE planner.issue_link SET replied = %s, replied_hold = %s WHERE ref = %s", (reason, hold or None, ref)
    )


def set_link_closing_said(conn: psycopg.Connection, ref: str, said: str) -> None:
    """Note the closing comment the issue's tracker took before it refused the close (closing.py)."""
    conn.execute("UPDATE planner.issue_link SET closing_said = %s WHERE ref = %s", (said, ref))


def set_link_approved(conn: psycopg.Connection, ref: str, approved: str) -> None:
    """Records what an issue says that may run (copies.text_hash): what an operator let run, or what it said while it was
    no outsider's. An outsider's later words differ from it (sweep.still_as_read)."""
    with conn.transaction():
        conn.execute("UPDATE planner.issue_link SET approved_hash = %s WHERE ref = %s", (approved, ref))


def set_link_content(conn: psycopg.Connection, ref: str, goal_id: str, content: str) -> None:
    """Records the hash of what the issue's work is, on the goal's link to it when it has one: a copy of the
    issue that turns up later is told by it."""
    with conn.transaction():
        conn.execute(
            "UPDATE planner.issue_link SET content_hash = %s "
            "WHERE ref = %s AND goal_id = %s AND content_hash IS DISTINCT FROM %s",
            (content, ref, goal_id, content),
        )


def earlier_copy(conn: psycopg.Connection, goal_id: str, ref: str, content: str) -> str | None:
    """The ref of an issue the goal took in before this one with the same hash of what its work is
    (copies.content_hash), or None. The issue the goal saw first is the original, so of
    two that are the same work it is always the same one that is the copy."""
    with conn.transaction():
        row = conn.execute(
            "SELECT other.ref FROM planner.issue_link other LEFT JOIN planner.issue_link mine ON mine.ref = %s "
            "WHERE other.goal_id = %s AND other.content_hash = %s AND other.ref <> %s AND NOT other.dropped "
            "AND (mine.ref IS NULL OR (other.first_seen_at, other.ref) < (mine.first_seen_at, mine.ref)) "
            "ORDER BY other.first_seen_at, other.ref LIMIT 1",
            (ref, goal_id, content, ref),
        ).fetchone()
    return row[0] if row else None


def set_link_held(
    conn: psycopg.Connection,
    ref: str,
    reason: str | None,
    kind: str | None = None,
    system: str | None = None,
    repo: str | None = None,
    changed: list[link_changes.Change] | None = None,
) -> None:
    """Hold the issue for an operator, saying why and what holds it (failures.HOLDS), or with None let it go on
    to be a task. system: the outside system a hold of kind `outside` waits on. repo: the repo its work is in, for an
    issue whose goal cannot add that repo (muxxy_devs.apart). An issue split, or being split,
    keeps the reason its split recorded. A hold clears a refusal from before: the card says one."""
    with conn.transaction(), link_changes.noting(conn, ref, changed):
        conn.execute(
            "UPDATE planner.issue_link SET held_reason = %s, held_kind = CASE WHEN %s::text IS NULL THEN NULL "
            "ELSE %s END, held_system = CASE WHEN %s::text IS NULL THEN NULL ELSE %s END, held_repo = %s, "
            "refused_reason = CASE WHEN %s::text IS NULL THEN refused_reason END "
            "WHERE ref = %s AND split_into IS NULL",
            (reason, reason, kind, reason, system, repo if reason is not None else None, reason, ref),
        )


def set_link_waits(conn: psycopg.Connection, ref: str, goal_id: str, waits: list[str]) -> None:
    """Record every issue the goal's issue waits for, which the sweep frees its blocked task by."""
    conn.execute(
        "UPDATE planner.issue_link SET depends_on = %s WHERE ref = %s AND goal_id = %s AND NOT dropped",
        (waits, ref, goal_id),
    )


def set_link_status(conn: psycopg.Connection, ref: str, goal_id: str, status: str | None, awaits: str | None) -> None:
    """Record the status the goal's issue is in and the one it waits for, or with None that it waits for none.
    Then a choice to leave it out goes too, since it is in that status now. A choice to include it stays."""
    conn.execute(
        "UPDATE planner.issue_link SET tracker_status = %s, awaits_status = %s, "
        "status_choice = CASE WHEN %s::text IS NULL THEN NULLIF(status_choice, 'leave_out') ELSE status_choice END "
        "WHERE ref = %s AND goal_id = %s",
        (status, awaits, awaits, ref, goal_id),
    )


def choose_statuses(conn: psycopg.Connection, goal_id: str, choices: dict[str, str]) -> None:
    """Record what the goal's owner chose for issues that wait for a status: include or leave_out, by ref. All
    of them or none.

    Raises:
        GoalError: One of them does not wait for a status in this goal now.
    """
    with conn.transaction():
        for ref, choice in choices.items():
            changed = conn.execute(
                "UPDATE planner.issue_link SET status_choice = %s WHERE ref = %s AND goal_id = %s "
                "AND awaits_status IS NOT NULL AND task_id IS NULL AND state = 'open' AND NOT dropped",
                (choice, ref, goal_id),
            )
            if changed.rowcount != 1:
                raise GoalError(f"{ref} no longer waits for a status in this goal. Reload the page and choose again")


def release_for_task(
    conn: psycopg.Connection,
    ref: str,
    goal_id: str,
    linked: bool = False,
    changed: list[link_changes.Change] | None = None,
) -> str:
    """Let the issue go on to be a task for the goal. Returns "released"; "split" when an operator split it, or
    is splitting it, and did not run it anyway, so it stays held; "gone" when an operator removed it from the
    goal or another goal holds it, so this goal makes no task for it. The sweep calls this just before it
    creates the task, as any of these may happen while it waits on the issue's sizing. Clearing held_reason
    under the row's lock closes claim_split and Run anyway to the issue until its task is recorded. With
    linked, the caller saw a link for the issue (it was sized, or held before): an absent one is "gone", since
    the goal's repo was removed and its taskless links with it."""
    with conn.transaction(), link_changes.noting(conn, ref, changed), conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "SELECT goal_id, dropped, split_into, run_anyway FROM planner.issue_link WHERE ref = %s FOR UPDATE",
            (ref,),
        )
        row = cur.fetchone()
        if row is None:
            return "gone" if linked else "released"
        if row["goal_id"] != goal_id or row["dropped"]:
            return "gone"
        if row["split_into"] is not None and not row["run_anyway"]:
            return "split"
        cur.execute(
            "UPDATE planner.issue_link SET held_reason = NULL, held_kind = NULL, held_system = NULL WHERE ref = %s",
            (ref,),
        )
        return "released"


def bind_task(
    conn: psycopg.Connection,
    ref: str,
    goal_id: str,
    repo: str,
    depends_on: list[str],
    task_id: str,
    title: str | None = None,
    labels: list[str] | None = None,
    changed: list[link_changes.Change] | None = None,
) -> bool:
    """Record the task the sweep just made for the issue, when the goal still covers it. Returns False, saving
    nothing, when it no longer does: an operator removed the issue's repo from the goal, or the issue itself,
    or another goal took it, while the task was being made. The caller then cancels the task.

    The goal's row is read under a share lock and the issue's link under an update lock, the rows a goal
    update and Remove from goal lock, so one of the two goes first. One that comes after finds the task
    recorded and deals with it: a goal update keeps an issue that has its task, and Remove from goal
    cancels it."""
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT repos FROM planner.goal WHERE id = %s FOR SHARE", (goal_id,))
        goal = cur.fetchone()
        if goal is None or repo.lower() not in [name.lower() for name in goal["repos"]]:
            return False
        cur.execute("SELECT goal_id, dropped FROM planner.issue_link WHERE ref = %s FOR UPDATE", (ref,))
        link = cur.fetchone()
        if link is not None and (link["goal_id"] != goal_id or link["dropped"]):
            return False
        with link_changes.noting(conn, ref, changed):
            cur.execute(
                "INSERT INTO planner.issue_link "
                "(ref, goal_id, repo, task_id, state, depends_on, refused_reason, title, labels) "
                "VALUES (%s, %s, %s, %s, 'open', %s, NULL, %s, %s) ON CONFLICT (ref) DO UPDATE SET "
                "task_id = EXCLUDED.task_id, state = 'open', depends_on = EXCLUDED.depends_on, refused_reason = NULL, "
                "title = COALESCE(EXCLUDED.title, planner.issue_link.title), "
                "labels = COALESCE(EXCLUDED.labels, planner.issue_link.labels), last_seen_at = now()",
                (ref, goal_id, repo, task_id, depends_on, title, labels),
            )
        return True


def claim_split(
    conn: psycopg.Connection, goal_id: str, ref: str, failed_task: str | None = None, taken_in: bool = False
) -> bool:
    """Claim a held issue for one split, so two answers never both create its smaller issues. Returns False
    when it was split already, or is being split. With failed_task, the issue is the one whose task (that id)
    failed for being too large for one run, rather than one held before it became a task. With taken_in, it is one
    the goal is taking in, which the issue builder splits whether or not anything holds it (taking_in.py)."""
    held = "held_reason IS NOT NULL AND task_id IS NULL" if failed_task is None else "task_id = %s"
    if taken_in:
        held = "task_id IS NULL"
    with conn.transaction():
        claimed = conn.execute(
            f"UPDATE planner.issue_link SET split_into = '{{}}' "
            f"WHERE ref = %s AND goal_id = %s AND split_into IS NULL AND {held} AND NOT dropped AND state = 'open' "
            "AND held_kind IS DISTINCT FROM 'person'",
            (ref, goal_id) if failed_task is None else (ref, goal_id, failed_task),
        )
        return claimed.rowcount == 1


def claim_rest(
    conn: psycopg.Connection,
    goal_id: str,
    ref: str,
    reason: str,
    changed: list[link_changes.Change] | None = None,
) -> bool:
    """Claim an issue whose split is unfinished (splits.unfinished), so two answers never both file the parts that are
    missing. It keeps the ones it has, and is held as split, with REASON. Returns False when its split is not
    unfinished: another answer claimed it, or its parts were taken back."""
    with conn.transaction(), link_changes.noting(conn, ref, changed):
        claimed = conn.execute(
            "UPDATE planner.issue_link SET held_kind = 'split', held_reason = %s WHERE ref = %s AND goal_id = %s "
            "AND cardinality(split_into) > 0 AND held_kind = 'size' AND task_id IS NULL AND NOT dropped "
            "AND state = 'open'",
            (reason, ref, goal_id),
        )
        return claimed.rowcount == 1


def record_split(
    conn: psycopg.Connection,
    ref: str,
    created: list[str],
    reason: str | None,
    changed: list[link_changes.Change] | None = None,
    unfinished: bool = False,
) -> None:
    """Record the issues a held issue was split into, and why it stays held. With none created, the claim is
    let go, so the issue may be split again. UNFINISHED: a part of its split could not be filed, so it is held for
    its size with the parts that were (splits.unfinished)."""
    with conn.transaction(), link_changes.noting(conn, ref, changed):
        if created:
            conn.execute(
                "UPDATE planner.issue_link SET split_into = %s, held_reason = %s, held_kind = %s, held_system = NULL WHERE ref = %s",
                (created, reason, "size" if unfinished else "split", ref),
            )
        else:
            conn.execute("UPDATE planner.issue_link SET split_into = NULL WHERE ref = %s", (ref,))


def second_base_fix(conn: psycopg.Connection, ref: str) -> bool:
    """Whether the issue is the second fix for a failing base."""
    found = conn.execute("SELECT 1 FROM planner.base_fix WHERE ref = %s AND strong", (ref,)).fetchone()
    return found is not None


def plan_covers(conn: psycopg.Connection, goal_id: str, ref: str, seen: frozenset[str] = frozenset()) -> bool:
    """Whether the goal's approved plan decided on the issue, and kept it, or on the issue it is a part of. Only
    then does it become a task (docs/technical-design.md, "Creating a goal")."""
    found = conn.execute(
        "SELECT 1 FROM planner.issue_link WHERE ref = %s AND goal_id = %s AND planned_at IS NOT NULL AND NOT dropped "
        # One the plan left for a person is decided on, and never runs.
        "AND held_kind IS DISTINCT FROM 'person'",
        (ref, goal_id),
    ).fetchone()
    if found is not None:
        return True
    # A part is covered when the issue it was split from is: a split of an issue no plan decided on runs nothing.
    parents = conn.execute(
        "SELECT ref FROM planner.issue_link WHERE goal_id = %s AND %s = ANY(split_into)", (goal_id, ref)
    ).fetchall()
    return any(parent not in seen and plan_covers(conn, goal_id, parent, seen | {ref}) for (parent,) in parents)


def parts_of_split(conn: psycopg.Connection, goal_id: str) -> dict[str, list[str]]:
    """The issues each of the goal's split issues was split into, by the split issue's ref."""
    rows = conn.execute(
        "SELECT ref, split_into FROM planner.issue_link WHERE goal_id = %s AND cardinality(split_into) > 0", (goal_id,)
    ).fetchall()
    return dict(rows)


def split_part(conn: psycopg.Connection, goal_id: str, ref: str) -> bool:
    """Whether the issue is a part one of the goal's issues was split into."""
    found = conn.execute(
        "SELECT 1 FROM planner.issue_link WHERE goal_id = %s AND %s = ANY(split_into) LIMIT 1", (goal_id, ref)
    ).fetchone()
    return found is not None


def run_anyway(conn: psycopg.Connection, goal_id: str, ref: str, read: str | None = None) -> dict:
    """Let a held issue become a task whatever its size and gaps. Returns the link as it was. read: what the issue said
    as the person let it run (copies.text_hash), which alone may run. None: what the next sweep finds.

    An issue with a task is held only for words an outsider changed since. Its task takes them from then on, before its
    next start.

    Raises:
        NotFound: The goal does not hold the issue.
        GoalError: The issue is not held, is being split, or was split. One being split has a claim
            (split_into empty) that is let go when the split creates nothing, and Run anyway is open to it
            again. One that was split is never run: its parts run in its place, and a task of its own beside
            them does the same work twice.
        auth.NotAllowed: The goal works on Muxxy's own repo, and the person is no Muxxy dev (muxxy_devs).
    """
    from meta_harness.planner import muxxy_devs

    muxxy_devs.check_reader(conn, goal_id)
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            f"SELECT {LINK_COLUMNS} FROM planner.issue_link WHERE ref = %s AND goal_id = %s FOR UPDATE", (ref, goal_id)
        )
        row = cur.fetchone()
        if row is None or row["dropped"]:
            raise NotFound(ref, f"{ref} is not one of this goal's issues. Reload the page to see the issues it has")
        if row["state"] != "open":
            raise GoalError(f"{ref} is {row['state']}: only an open issue becomes a task")
        reread = row["task_id"] and row["held_kind"] == "reread"
        if not row["held_reason"] or (row["task_id"] and not reread):
            raise GoalError(f"{ref} is not waiting on anything, so there is nothing to run anyway")
        if row.get("held_kind") == "person":
            raise GoalError(f"{ref} waits for a step only a person can take: do the step, then press Done")
        if row["split_into"] == []:
            # claim_split holds the row's lock only while it claims, so this check is what keeps a split's
            # smaller issues and the original's task from both starting.
            raise GoalError(f"{ref} is being split: run it anyway once the split ends")
        if row["split_into"]:
            parts = ", ".join(row["split_into"])
            raise GoalError(
                f"{ref} was split into {parts}, which run in its place: running it too would do the same work "
                "twice. It closes by itself once they are all done, so nothing is needed here"
            )
        if not reread and not plan_covers(conn, goal_id, ref) and row.get("held_kind") != "size":
            # No plan, no start: an issue its goal's approved plan never decided on is planned before it runs. One
            # held for its size is kept whole, and is then planned as any issue that joined after the plan.
            raise GoalError(f"{ref} is not in the goal's approved plan. Press Plan again to plan it")
        cur.execute(
            "UPDATE planner.issue_link SET held_reason = NULL, held_kind = NULL, held_system = NULL, run_anyway = true, "
            "approved_hash = %s WHERE ref = %s",
            (read, ref),
        )
        return _link(row)


def _plan_row(cur: psycopg.Cursor[Any], goal_id: str, ref: str, repo: str) -> dict | None:
    """The issue's link, locked, for a plan to settle; made, as the goal's, when the issue has none yet (a
    label's issue the goal has not swept). None when the goal cannot settle it: its task is under way.

    Raises:
        GoalError: Another open goal holds the issue.
    """
    with db.step_as(cur.connection, HOLDS):
        row = _holder(cur.connection, ref)
        if row and row["id"] != goal_id:
            if _holds(row):
                raise GoalError(_refused(ref, row))
            move_link(cur.connection, ref, goal_id)
            row = None
        if row is None:
            cur.execute(
                "INSERT INTO planner.issue_link (ref, goal_id, repo, state, depends_on) "
                "VALUES (%s, %s, %s, 'open', '{}')",
                (ref, goal_id, repo),
            )
            return {"task_id": None}
    return None if row["task_id"] else row


def waits_of(named: list[str], link: dict[str, Any] | None) -> list[str]:
    """What an issue's task waits on: what the issue's own text names (named), and what its goal's plan says, less
    the issues a person chose to start it without (plan_waits.py). link: the goal's link of the issue."""
    link = link or {}
    without = link.get("starts_without") or []
    every: list[str] = [*named, *(link.get("plan_depends_on") or [])]
    return [ref for ref in dict.fromkeys(every) if ref not in without]


def waits_for(conn: psycopg.Connection, ref: str, other: str) -> bool:
    """Whether the open issue waits for the other one, by every goal's record: the goals may be different people's. It
    does by itself or through others, or when its goal starts only once the other one's goal ends. A task that waited
    for it would then wait for itself."""
    return (ref, other) in waiting_for(conn, [(ref, other)])


def waiting_for(conn: psycopg.Connection, pairs: Collection[tuple[str, str]]) -> set[tuple[str, str]]:
    """Those of these pairs whose first issue waits for the other one (`waits_for`). Every issue that waits, itself or
    through others, is read with those as far from the start as it is, so many pairs take no more reads than the longest
    of their chains."""
    if not pairs:
        return set()
    with db.step_as(conn, HOLDS):
        links: dict[str, dict] = {}
        waits: dict[str, list[str]] = {}
        left = {ref for ref, _ in pairs}
        while left:
            links |= links_of(conn, sorted(left))
            waits |= {ref: _open_waits(links.get(ref)) for ref in left}
            left = {each for ref in left for each in waits[ref]} - waits.keys()
        ends = links_of(conn, sorted({other for _, other in pairs}))
        after: dict[tuple[str, str], bool] = {}

        def goal_waits(goal_id: str, for_goal: str) -> bool:
            if (goal_id, for_goal) not in after:
                after[goal_id, for_goal] = _starts_after(conn, goal_id, for_goal)
            return after[goal_id, for_goal]

        def meets(ref: str, other: str) -> bool:
            chain, last = [ref], ends.get(other)
            for each in chain:
                chain += [one for one in waits[each] if one not in chain]
                is_open = each in links and links[each]["state"] != "closed"
                if other in waits[each] or (is_open and last and goal_waits(links[each]["goal_id"], last["goal_id"])):
                    return True
            return False

        return {(ref, other) for ref, other in pairs if meets(ref, other)}


def _open_waits(link: dict[str, Any] | None) -> list[str]:
    """What an open issue waits on (waits_of), nothing for a closed one or one no goal has."""
    return [] if link is None or link["state"] == "closed" else waits_of(link.get("depends_on") or [], link)


def _starts_after(conn: psycopg.Connection, goal_id: str, other: str) -> bool:
    """Whether the goal has not started and waits for the other goal to end (start_after.py), itself or through
    others."""
    row = conn.execute(
        "WITH RECURSIVE awaited(id) AS ("
        "SELECT unnest(start_after) FROM planner.goal WHERE id = %s AND status = 'paused' "
        "UNION SELECT unnest(g.start_after) FROM planner.goal g JOIN awaited a ON g.id = a.id WHERE g.status = 'paused') "
        "SELECT 1 FROM awaited WHERE id = %s LIMIT 1",
        (goal_id, other),
    ).fetchone()
    return row is not None


def add_plan_wait(conn: psycopg.Connection, goal_id: str, ref: str, waits_for: str) -> None:
    """The goal's issue also waits for this one from now on, beside what its text and its plan name (waits_of)."""
    conn.execute(
        "UPDATE planner.issue_link SET plan_depends_on = array_append(coalesce(plan_depends_on, '{}'), %(on)s) "
        "WHERE ref = %(ref)s AND goal_id = %(goal)s AND NOT %(on)s = ANY(coalesce(plan_depends_on, '{}'))",
        {"on": waits_for, "ref": ref, "goal": goal_id},
    )


def plan_keep(
    conn: psycopg.Connection,
    goal_id: str,
    ref: str,
    repo: str,
    depends_on: list[str],
    without: list[str] | None = None,
    changed: list[link_changes.Change] | None = None,
) -> None:
    """An approved plan takes the issue into the goal as it is, waiting on depends_on beside what its own text
    names. It is the goal's whether or not its label swept it in yet, and is not held again for its size. without: the
    issues a person chose to start the plan's tasks without, kept with any chosen before: its own text may still
    name them."""
    with conn.transaction(), link_changes.noting(conn, ref, changed), conn.cursor(row_factory=dict_row) as cur:
        _plan_row(cur, goal_id, ref, repo)
        cur.execute(
            "UPDATE planner.issue_link SET planned_at = now(), plan_depends_on = %s, dropped = false, "
            "held_reason = NULL, held_kind = NULL, held_system = NULL, "
            "starts_without = ARRAY(SELECT DISTINCT unnest(starts_without || %s::text[])) "
            "WHERE ref = %s AND goal_id = %s",
            (list(dict.fromkeys(depends_on)), list(without or []), ref, goal_id),
        )


def plan_leave_out(conn: psycopg.Connection, goal_id: str, ref: str, repo: str) -> bool:
    """An approved plan leaves the issue out of the goal: marked removed, so the goal's label does not sweep
    it in. Returns False, changing nothing, for an issue whose task is already under way. Its caller records each
    issue this newly took out of the goal (membership.left)."""
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        if _plan_row(cur, goal_id, ref, repo) is None:
            return False
        cur.execute(
            "UPDATE planner.issue_link SET dropped = true, planned_at = now(), still_since = NULL, stuck_at = NULL, "
            "stuck_step_at = NULL, last_seen_at = now() WHERE ref = %s",
            (ref,),
        )
        return True


def plan_for_person(
    conn: psycopg.Connection,
    goal_id: str,
    ref: str,
    repo: str,
    reason: str,
    fix_at: str | None,
    changed: list[link_changes.Change] | None = None,
) -> bool:
    """An approved plan leaves the issue for a person: no change to the repository does its work. It stays the
    goal's, held with the step (reason, which starts person_steps.PREFIX) and where it is done, and never runs
    (person_steps.py). Returns whether it is newly held so, for its readers to be told once: False for one held so
    already, and, changing nothing, for one whose task is already under way."""
    with conn.transaction(), link_changes.noting(conn, ref, changed), conn.cursor(row_factory=dict_row) as cur:
        if _plan_row(cur, goal_id, ref, repo) is None:
            return False
        cur.execute("SELECT held_kind, dropped FROM planner.issue_link WHERE ref = %s", (ref,))
        was = cur.fetchone()
        already = was is not None and was["held_kind"] == "person" and not was["dropped"]
        cur.execute(
            "UPDATE planner.issue_link SET held_reason = %s, held_kind = 'person', held_fix_at = %s, "
            "held_system = NULL, run_anyway = false, dropped = false, planned_at = now(), last_seen_at = now() "
            "WHERE ref = %s",
            (reason, fix_at, ref),
        )
        return not already


def ran_for_person(
    conn: psycopg.Connection,
    goal_id: str,
    ref: str,
    task_id: str,
    reason: str,
    fix_at: str | None,
    changed: list[link_changes.Change] | None = None,
) -> bool:
    """The issue's task closed because no change to the repository can do its work: it is held for a person, as a
    plan's leaving it for one holds it (plan_for_person), and its task is let go so the hold reads as one. False,
    changing nothing, when its link holds another task, or none."""
    with conn.transaction(), link_changes.noting(conn, ref, changed):
        found = conn.execute(
            "UPDATE planner.issue_link SET held_reason = %s, held_kind = 'person', held_fix_at = %s, "
            "held_system = NULL, run_anyway = false, task_id = NULL, last_seen_at = now() "
            "WHERE ref = %s AND goal_id = %s AND task_id = %s AND NOT dropped RETURNING ref",
            (reason, fix_at, ref, goal_id, task_id),
        ).fetchall()
    return bool(found)


def plan_split(
    conn: psycopg.Connection,
    goal_id: str,
    ref: str,
    repo: str,
    into: list[str],
    reason: str,
    changed: list[link_changes.Change] | None = None,
) -> bool:
    """An approved plan replaces the issue with the tasks it was split into: it stays the goal's, held, with no
    task of its own. Returns False, changing nothing, for an issue whose task is already under way."""
    with conn.transaction(), link_changes.noting(conn, ref, changed), conn.cursor(row_factory=dict_row) as cur:
        if _plan_row(cur, goal_id, ref, repo) is None:
            return False
        cur.execute(
            "UPDATE planner.issue_link SET split_into = %s, held_reason = %s, held_kind = 'by_plan', held_system = NULL, run_anyway = false, "
            "planned_at = now(), "
            "dropped = false WHERE ref = %s",
            (into, reason, ref),
        )
        return True


def set_link_state(
    conn: psycopg.Connection, ref: str, state: str, changed: list[link_changes.Change] | None = None
) -> None:
    with conn.transaction(), link_changes.noting(conn, ref, changed):
        conn.execute("UPDATE planner.issue_link SET state = %s, last_seen_at = now() WHERE ref = %s", (state, ref))


def close_link(conn: psycopg.Connection, ref: str) -> str:
    """Marks the goal's open issue closed. Returns when, or "" when it was not open: another pass recorded the
    close first. So one close is recorded once, and a close after a reopen is a new one (sweep._closed)."""
    with conn.transaction():
        row = conn.execute(
            "UPDATE planner.issue_link SET state = 'closed', last_seen_at = now() WHERE ref = %s AND state = 'open' "
            "RETURNING last_seen_at",
            (ref,),
        ).fetchone()
    return row[0].isoformat() if row else ""


def set_parent(conn: psycopg.Connection, goal_id: str, ref: str) -> None:
    """Names the issue the goal's plan creates its issues under, in its tracker settings: the epic made for a
    goal planned from a specification. The rest of what the goal told its tracker stays as it is."""
    with conn.transaction():
        conn.execute(
            "UPDATE planner.goal SET tracker_settings = coalesce(tracker_settings, '{}'::jsonb) || "
            "jsonb_build_object('parent', %s::text), updated_at = now() WHERE id = %s",
            (ref, goal_id),
        )


def autonomy_of(row: dict) -> str:
    """The goal's autonomy: what it stores, or for a goal from before the setting, what its auto_merge says."""
    return row.get("autonomy") or ("full" if row.get("auto_merge") else "standard")


LISTS = ("start_after", "start_after_refs")


def _stored(column: str, value: Any) -> Any:
    """A goal field as its column holds it: repo_reasons and the start-after pairs are JSON."""
    if value is None:
        return None
    if column == "repo_reasons":
        return Jsonb(value)
    if column == "start_after_refs":
        return Jsonb([{"ref": ref, "repo": repo} for ref, repo in value])
    return value


def _lists(row: dict) -> dict:
    """The goal's list columns as a goal holds them, from its row: a null column reads as [], and each
    start-after pair as (ref, repo). update compares a new value with this reading, so what it reports as
    changed is what a read of the goal would show changed."""
    return {
        "start_after": list(row["start_after"] or []),
        "start_after_refs": [(p["ref"], p["repo"]) for p in row["start_after_refs"] or []],
    }


def _goal(row: dict) -> dict:
    row.update(_lists(row))
    row["autonomy"] = autonomy_of(row)
    row["intake_at"] = row["intake_at"].isoformat() if row["intake_at"] else None
    row["budget_reached_month"] = row["budget_reached_month"].isoformat() if row["budget_reached_month"] else None
    for key in ("created_at", "updated_at", "started_at", "closed_at", "plan_approved_at"):
        row[key] = row[key].isoformat() if row[key] else None
    row["latitude"] = float(row["latitude"])
    for key in ("max_usd", "spent_usd", "budget_reached_usd", "budget_resume_to"):
        row[key] = str(row[key]) if row[key] is not None else None
    return budget.view(row, config_store.budget_policy(), config_store.goal_spend_ceiling())


def _link(row: dict) -> dict:
    for key in ("first_seen_at", "last_seen_at"):
        row[key] = row[key].isoformat()
    for key in ("planned_at", "still_since", "stuck_at", "stuck_step_at"):
        if key in row:
            row[key] = row[key].isoformat() if row[key] else None
    return row


# The columns of a goal and of an issue link that another package's query joins: the query puts one of these where the
# table's name would be, and each name in them stays when the table changes.
GOALS_TO_JOIN: LiteralString = "SELECT id, status, owner, created_by FROM planner.goal"
LINKS_TO_JOIN: LiteralString = "SELECT ref, goal_id, task_id, state, dropped, split_into FROM planner.issue_link"


def titles(conn: psycopg.Connection, goal_ids: list[str]) -> list[tuple[str, str]]:
    """Each of these goals' id and title. A goal with no title yet is left out."""
    return conn.execute(
        "SELECT id, title FROM planner.goal WHERE id = ANY(%s) AND title IS NOT NULL", (goal_ids,)
    ).fetchall()


def rename_source(conn: psycopg.Connection, was: tuple[str, str], now: tuple[str, str]) -> None:
    """Gives each goal made from the source `was` the source `now`: what made it, and which one of those."""
    conn.execute(
        "UPDATE planner.goal SET source = ARRAY[%s, %s]::text[] WHERE source = ARRAY[%s, %s]::text[]", (*now, *was)
    )


def open_goals_with(conn: psycopg.Connection, refs: list[str]) -> list[dict[str, Any]]:
    """Which of these issues an open goal holds: each one's ref with that goal's id, and the audience, watch and label
    that say whether it is the Self-healing system (goal_types.is_self_healing)."""
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(
            "SELECT l.ref, g.id, g.audience, g.watch, g.label FROM planner.issue_link l "
            "JOIN planner.goal g ON g.id = l.goal_id WHERE l.ref = ANY(%s) AND NOT l.dropped "
            "AND g.status = ANY(%s)",
            (refs, list(OPEN_GOAL_STATUSES)),
        ).fetchall()


def goal_statuses(conn: psycopg.Connection, goal_ids: list[str]) -> list[tuple[str, str]]:
    """Each of these goals' id and status."""
    with conn.cursor(row_factory=tuple_row) as cur:
        return cur.execute("SELECT id, status FROM planner.goal WHERE id = ANY(%s)", (goal_ids,)).fetchall()


def goal_autonomies(conn: psycopg.Connection, goal_ids: list[str]) -> list[tuple[str, str | None]]:
    """Each of these goals' id and level of autonomy, None for one that has none saved."""
    with conn.cursor(row_factory=tuple_row) as cur:
        return cur.execute("SELECT id, autonomy FROM planner.goal WHERE id = ANY(%s)", (goal_ids,)).fetchall()


def title_and_statement(conn: psycopg.Connection, goal_id: str) -> dict[str, Any] | None:
    """The words a goal is named from (goal_title)."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT title, statement FROM planner.goal WHERE id = %s", (goal_id,))
        return cur.fetchone()


def base_fix_of_task(conn: psycopg.Connection, task_id: str) -> TupleRow | None:
    """A row when the task is the one that fixes its repo's failing base (base_fix.py), else None."""
    return conn.execute(
        "SELECT 1 FROM planner.base_fix f JOIN planner.issue_link l ON l.ref = f.ref WHERE l.task_id = %s",
        (task_id,),
    ).fetchone()


def owner_and_creator(conn: psycopg.Connection, goal_id: str) -> TupleRow | None:
    """The goal's owner and who created it, as owners.owner_of reads them, whoever asks. None for no such goal."""
    return conn.execute("SELECT owner, created_by FROM planner.goal WHERE id = %s", (goal_id,)).fetchone()


def waits_of_links(conn: psycopg.Connection, refs: list[str], task_ids: list[str]) -> list[dict[str, Any]]:
    """What the link of each of these issues, and of the issue of each of these tasks, says that the issue waits on."""
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(
            "SELECT ref, task_id, depends_on, plan_depends_on, starts_without FROM planner.issue_link "
            "WHERE ref = ANY(%s) OR task_id = ANY(%s)",
            (refs, task_ids),
        ).fetchall()
