"""A goal's plan as a person deciding on it needs it: its state, its one decision, and a few figures.

The Plan page shows a plan so that the operator can decide in a few seconds: what is being asked, with the
buttons that answer it; a handful of figures (tasks, repos, the most it may spend); what changed since the
version it is compared with, as counts; and the versions it has had. The first principle this serves is to
reduce decision drag: everything shown helps the decision, and costs as little reading as it allows.

What the plan asks is decided in `actions.plan_decision`, from the goal's records, like every need. This
module works out the figures and the comparison it is given, and reads the plan's versions.
"""

from decimal import Decimal
from typing import Any

import psycopg
from psycopg.rows import dict_row

from meta_harness.planner import plan_pass, plan_waits, plans

# Who makes a plan version that is the planner's own work.
PLANNER = "planner"
# The sources of a version an operator made or took: what a later version is compared with.
_OPERATORS = ("edited",)


def versions(conn: psycopg.Connection, goal_id: str) -> list[dict[str, Any]]:
    """The plan's versions, oldest first, each with who or what made it, how many tasks it has, and whether
    its tasks became issues (`built`). The tasks themselves are left out: `plans.at` reads one version whole."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "SELECT version, source, created_by, created_by_app, created_at, note, stopped_at, jsonb_array_length(drafts) AS tasks, "
            "jsonb_array_length(invalid) AS problems, coalesce(created, '{}'::jsonb) <> '{}'::jsonb AS built "
            "FROM planner.plan WHERE goal_id = %s ORDER BY version",
            (goal_id,),
        )
        rows = cur.fetchall()
    for row in rows:
        row["created_at"] = row["created_at"].isoformat()
    return rows


def earlier(conn: psycopg.Connection, goal_id: str) -> list[dict[str, Any]]:
    """Every issue the goal's plans before the newest one decided on and the newest does not, the newest plan's first,
    each once with the last decision on it, as a plan's `items` hold it, and the `version` that made it. A goal that
    watches its label writes a plan for each batch of issues it takes in, so its newest plan is only its last batch.

    A task a plan wrote is listed as the issue it became, kept as it is. Only what an approved plan decided is here:
    the issue's link says one did (`planned_at`). One a person removed from the goal is not: it is the goal's no
    longer."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "SELECT ref, repo, title, dropped FROM planner.issue_link WHERE goal_id = %s AND planned_at IS NOT NULL",
            (goal_id,),
        )
        links = {row["ref"]: row for row in cur.fetchall()}
        cur.execute(
            "SELECT version, items, issues, drafts, created FROM planner.plan WHERE goal_id = %s ORDER BY version DESC",
            (goal_id,),
        )
        saved = cur.fetchall()
    found: list[dict[str, Any]] = []
    seen = {item["ref"] for plan in saved[:1] for item in _decided(plan)}
    for plan in saved[1:]:
        titles = {str(issue.get("ref")): str(issue.get("title") or "") for issue in plan["issues"] or []}
        for item in _decided(plan):
            link = links.get(item["ref"])
            if link is None or item["ref"] in seen:
                continue
            # An issue a plan leaves for a person stays the goal's, held. One it leaves out for good does not.
            leaves = item["decision"] == plans.LEAVE_OUT and not plans.left_for_person(item)
            if leaves and not link["dropped"]:
                # The goal still has it, so nobody approved this plan: the one before it holds.
                continue
            seen.add(item["ref"])
            if link["dropped"] and not leaves:
                # A person removed it since.
                continue
            title = link["title"] or titles.get(item["ref"]) or item["ref"]
            found.append({**item, "repo": link["repo"], "title": title, "version": plan["version"]})
    return found


def _decided(plan: dict[str, Any]) -> list[dict[str, Any]]:
    """A saved plan's decision on each issue: the ones the goal had, then the ones its new tasks became, kept as they
    are. A wait on a new task, and an issue one replaced, name the issue that task became."""
    created = plan["created"] or {}

    def refs(names: list[str]) -> list[str]:
        return [ref for name in names for ref in plans.made_of(created, name) or [name]]

    items = [plans.clean_item(item) for item in plan["items"] or []]
    for draft in plan["drafts"] or []:
        for ref in plans.made_of(created, str(draft.get("draft_id") or "")):
            items.append(plans.clean_item({"ref": ref, "decision": plans.KEEP, "depends_on": draft.get("depends_on")}))
    return [
        {**item, "depends_on": refs(item["depends_on"]), "replaced_by": refs(item["replaced_by"])} for item in items
    ]


def baseline(history: list[dict[str, Any]]) -> int | None:
    """The version the latest one is compared with: the last an operator made, else the first of the planner's
    own run of versions. None when the latest is itself the baseline, so there is nothing to compare.

    A version whose tasks became issues (`built`) is compared with nothing after it. The plan that follows it
    plans the goal's later work, or plans over those issues: set against the built plan, it read as that plan's
    tasks removed.

    Every operator sees the same comparison, since it comes from the versions and not from who looked when."""
    built = max((n for n, row in enumerate(history[:-1]) if row.get("built")), default=-1)
    history = history[built + 1 :]
    if len(history) < 2:
        return None
    latest = history[-1]
    if latest["source"] in _OPERATORS and latest["created_by"] != PLANNER:
        return None
    for row in reversed(history[:-1]):
        if row["source"] in _OPERATORS and row["created_by"] != PLANNER:
            return row["version"]
    return history[0]["version"]


def changes(conn: psycopg.Connection, goal_id: str, plan: dict) -> dict[str, Any] | None:
    """What the plan changes about its baseline, as counts by kind and the tasks of each; None when it is the
    baseline, or nothing differs."""
    since = baseline(versions(conn, goal_id))
    before = plans.at(conn, goal_id, since) if since is not None else None
    if before is None:
        return None
    found = plans.diff(before, plan)
    if not any(found.values()):
        return None
    return {"from_version": since, "lines": plans.diff_lines(found), "diff": found}


def tasks_of(plan: dict) -> list[dict[str, Any]]:
    """Every task the plan runs: its new drafts, and each picked issue it keeps and runs as it is. A kept
    issue is given the title, repo and size of the issue the plan was made over, and the issues it waits on."""
    by_ref = {str(i.get("ref")): i for i in plan.get("issues") or []}
    kept = [
        {
            "title": (by_ref.get(item["ref"]) or {}).get("title") or "",
            "repo": (by_ref.get(item["ref"]) or {}).get("repo") or "",
            "size": (by_ref.get(item["ref"]) or {}).get("size") or "",
            "depends_on": item.get("depends_on") or [],
        }
        for item in plan.get("items") or []
        if item.get("decision") == plans.KEEP
    ]
    return [*(plan.get("drafts") or []), *kept]


def glance(goal: dict, plan: dict, by_size: dict[str, str], parallel: int | None) -> dict[str, Any]:
    """The plan's figures for a glance: how many tasks, in which repos, the most they may spend against the
    goal's budget, how many can start at once, and how many questions are open.

    The most a plan may spend is each task's spend limit for its size, summed: an upper bound, and said as
    one. It is given only when every task has a size: a guess for the ones not sized yet made a plan of sixty
    such tasks read as $1,200, twelve times its goal's budget. Until then the page says how many are not
    sized."""
    drafts = tasks_of(plan)
    limits = {size: Decimal(str(usd)) for size, usd in (by_size or {}).items()}
    unsized = sum(1 for d in drafts if str(d.get("size") or "") not in limits)
    may_spend = sum((limits.get(str(d.get("size") or ""), Decimal(0)) for d in drafts), Decimal(0))
    waiting_for_nothing = sum(1 for d in drafts if not d.get("depends_on"))
    return {
        "tasks": len(drafts),
        "repos": sorted({d["repo"] for d in drafts if d.get("repo")}),
        "may_spend_usd": None if unsized or not drafts else str(may_spend.quantize(Decimal("0.01"))),
        "budget_usd": None if goal.get("max_usd") is None else str(goal["max_usd"]),
        # Only while the plan is being decided: once the goal is past planning its tasks say what runs.
        "can_start": (min(waiting_for_nothing, parallel) if parallel else waiting_for_nothing)
        if plan_pass.planning(goal)
        else None,
        # Its gaps, and the issues in no goal that its tasks wait on (plan_waits.py).
        "open_questions": len(plan.get("gaps") or []) + len(plan_waits.asked(goal, plan)),
        "unsized": unsized,
    }


def sized_drafts(plan: dict, by_size: dict[str, str]) -> list[dict[str, Any]]:
    """The plan's new tasks with their `size` (empty when none) and `limit_usd`: the most the task may spend, with
    two decimals, or None when it has no size or its size has no limit. Read from the same limits as `glance`, so
    the figures add up to its `may_spend_usd`. Kept issues are not here: the groups hold only new tasks."""
    out = []
    for d in plan.get("drafts") or []:
        size = str(d.get("size") or "")
        limit = (by_size or {}).get(size)
        out.append(
            {
                **d,
                "size": size,
                "limit_usd": None if limit is None else str(Decimal(str(limit)).quantize(Decimal("0.01"))),
            }
        )
    return out


def added(plan: dict) -> list[dict[str, Any]]:
    """What the planning run added for each kept issue: its ref with the `checks` and `paths` it worked out,
    for each issue that has either. The Plan page shows them as "Muxxy added", and approving the plan writes
    them to the issue."""
    return [
        {"ref": item["ref"], "checks": item.get("checks") or [], "paths": item.get("paths") or []}
        for item in plan.get("items") or []
        if item.get("decision") == plans.KEEP and (item.get("checks") or item.get("paths"))
    ]
