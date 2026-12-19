"""A goal built a few tasks at a time: the work a plan leaves for later, and the run that plans it.

A planning run was asked to break a whole goal down in one plan. A large specification came back as 20 to 53
tasks. Each was sized, the oversized ones went back to the planner, and a plan went through eight versions
without becoming one a person could approve. Tasks planned all at once also wait on each other, and the later
ones are written against code the earlier ones then change.

So a plan writes a few new tasks, the ones that come first (`most`, the planning configuration's
`max_new_tasks`), and names the rest as later work, one line each. The planning run writes those lines among
its gaps, each starting with `OPENING` (`rule`), and they are kept on the plan apart from its gaps
(`planner.plan.later`).

- `told` is what a planning run is told: the rule, the later work the plan so far names, and what the goal's
  issues built. A goal that only plans, and one that watches a label, are planned as before (`applies`).
- `lines` takes the later work out of a run's gaps, and `kept` says which lines the next version holds. `cut`
  keeps the first tasks of a run that wrote more than a plan may hold, and names the others as later work.
- `waits` says the goal's newest plan names later work. Such a goal is not met when its tasks end
  (sweep.py): `start` starts the run that plans that work, as Muxxy's own, at every autonomy level, and
  sends the goal back to planning. Its plan is sized, reviewed and approved as any plan is.
- That run writes no task when nothing is left to build (`nothing_left`). The planner then sends the goal
  back to work, and its sweep ends it.

The chain ends by itself. A later run starts only for a plan that names later work, whose tasks have all
ended. A later run that writes no task ends it, whatever else it says. Each run counts against the goal's
budget, and no goal starts more planning runs in an hour than planning_spend.runaway allows.
"""

import asyncio
import re
from typing import Any, Awaitable, Callable

from meta_harness import db, outbound, prompts
from meta_harness.planner import goal_moves, goal_types, plans, store

# How a planning run starts a gap that names work for a later plan (config/prompts/plan-goal-later.txt).
OPENING = "Later:"
# The most new tasks one plan holds, when the planning configuration does not say.
DEFAULT_MOST = 5
SETTING = "max_new_tasks"
# The planning task that plans a goal's later work, by its external ref.
_RUN = re.compile(r":later$")
# How many of the goal's issues a planning run is shown with how each ended.
MAX_BUILT = 60
# What a later run's plan says of work it named and wrote no task for: it ends the chain, and a person reads it.
NOT_PLANNED = "Not planned:"


def most(config: dict[str, Any]) -> int:
    """The most new tasks one plan holds. A configuration from before the setting gets the default."""
    found = config.get(SETTING, DEFAULT_MOST)
    return found if isinstance(found, int) and not isinstance(found, bool) and found >= 1 else DEFAULT_MOST


def check(config: dict[str, Any]) -> list[str]:
    """What is wrong with the setting, for the planning configuration's check; empty when it is fine or absent."""
    value = config.get(SETTING, DEFAULT_MOST)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return [
            f"{SETTING} must be a whole number above 0: the most new tasks one plan holds. Muxxy plans the "
            "rest of a goal when those tasks have ended"
        ]
    return []


def applies(goal: dict[str, Any]) -> bool:
    """Whether the goal is built a few tasks at a time. A goal that stops after its plan is asked for every task
    now, since nothing is built that a later plan could follow. A watching goal takes its issues in as they come
    (goal_types)."""
    return not goal_types.stops_after_plan(goal) and not goal_types.takes_in(goal)


def rule(config: dict[str, Any]) -> prompts.Prompt:
    """What a planning run is told about how many tasks a plan holds and how it names the rest."""
    return prompts.render("plan-goal-later", most=str(most(config)), opening=OPENING)


def _built(goal_id: str) -> list[str]:
    """The goal's issues whose work has ended, each with how it ended, oldest first: what a run that plans
    later work builds on. An issue a task is still on is not listed: it is not the plan's to decide."""
    with db.session(autocommit=True) as conn:
        links = store.links(conn, goal_id)
    ended = [link for link in links if link["state"] != "open" or link.get("set_aside")]
    return [
        f"- {link.get('title') or link['ref']} [{'done' if link['state'] != 'open' else 'set aside, not built'}]"
        for link in ended[-MAX_BUILT:]
    ]


def told(goal: dict[str, Any], config: dict[str, Any], latest: dict[str, Any] | None) -> prompts.Prompt | None:
    """The planning prompt's part about later work, None for a goal it does not apply to: the rule, then the
    later work the goal's newest plan names, then what the goal's issues built so far. latest: that plan."""
    if not applies(goal):
        return None
    parts = [rule(config)]
    if named := list((latest or {}).get("later") or []):
        listed = "\n".join(f"- {line}" for line in named)
        parts.append(prompts.render("plan-goal-later-named", later=listed, opening=OPENING))
    if built := _built(goal["id"]):
        parts.append(prompts.render("plan-goal-later-built", built="\n".join(built)))
    return prompts.joined("\n\n", parts)


def lines(gaps: list[str]) -> tuple[list[str], list[str]]:
    """A planning run's gaps as (the later work it named, without the opening, each once; the other gaps)."""
    later, rest = [], []
    for gap in gaps:
        said = str(gap).strip()
        if said.lower().startswith(OPENING.lower()):
            if line := said[len(OPENING) :].strip():
                later.append(line)
        else:
            rest.append(gap)
    return list(dict.fromkeys(later)), rest


def kept(wrote: list[str], before: list[str], finished: bool) -> list[str]:
    """The later work a run's plan holds. wrote: the lines the run named. before: the lines of the goal's newest
    plan. finished: the run planned the goal's later work, ended well and recorded a summary.

    The lines a run names replace the ones before it. A run that names none leaves them standing, unless it is
    the run whose work is to plan them: a resize, a review's fix or a person's Plan again that forgot the lines
    would end the goal with that work unplanned, and a line kept too long costs one planning run that writes
    no task."""
    if wrote or finished:
        return wrote
    return list(before)


def cut(
    drafts: list[dict[str, Any]], items: list[dict[str, Any]], limit: int
) -> tuple[list[dict[str, Any]], list[str]]:
    """The plan's tasks within what one plan holds, and the titles of those left for later. The first `limit`
    new tasks stay, in dependency order, each with everything it waits on. A task that replaces an issue the
    plan splits always stays and is not counted: its issue names it. A task that stays waits on no task that
    left.

    A planning run is told the limit and usually keeps to it. One that does not would bring back the plan of
    fifty tasks, so the limit is held here, with no run sent back for it."""
    named = {d for item in items if item.get("decision") == plans.SPLIT for d in item.get("replaced_by") or []}
    if sum(1 for d in drafts if d["draft_id"] not in named) <= limit:
        return drafts, []
    ids = {d["draft_id"] for d in drafts}
    stays: set[str] = set()
    counted = 0
    for draft in plans.ordered(drafts):
        waits = [dep for dep in draft["depends_on"] if dep in ids and dep != draft["draft_id"]]
        if draft["draft_id"] in named:
            stays.add(draft["draft_id"])
        elif counted < limit and all(dep in stays for dep in waits):
            stays.add(draft["draft_id"])
            counted += 1
    left = ids - stays
    within = [
        {**d, "depends_on": [dep for dep in d["depends_on"] if dep not in left]}
        for d in drafts
        if d["draft_id"] in stays
    ]
    return within, list(dict.fromkeys(d["title"] or d["draft_id"] for d in drafts if d["draft_id"] in left))


def is_run(task: dict[str, Any]) -> bool:
    """Whether the planning task plans a goal's later work (`start`)."""
    return bool(_RUN.search(str(task.get("external_ref") or "")))


def ref(goal_id: str, version: int) -> str:
    """The external ref of the run that plans the later work a plan version names: one run for a version."""
    return f"plan:{goal_id}:{version}:later"


def after_ended(drafts: list[dict[str, Any]], ended: set[str]) -> list[dict[str, Any]]:
    """A later run's tasks, none waiting on a task of the plan before it: those have ended, and a plan names
    only its own tasks and the goal's open issues."""
    own = {d["draft_id"] for d in drafts}
    return [{**d, "depends_on": [dep for dep in d["depends_on"] if dep in own or dep not in ended]} for d in drafts]


def not_planned(left: list[str]) -> list[str]:
    """The gaps a later run's plan gets for work it named and wrote no task for. Such a plan ends the chain, so
    the lines are said to the person and are no longer later work: a run that planned nothing would otherwise
    be started again for the same lines, each time for nothing."""
    return [f"{NOT_PLANNED} {line}" for line in left]


async def plain(found: list[str], before: list[str]) -> list[str]:
    """The later work as the Plan page shows it: each line a run wrote goes through the writing pass, as its
    gaps do. A line the plan already held had its pass, and one the pass leaves nothing of stays as written."""
    new = [line for line in found if line not in before]
    if not new:
        return found
    said = await outbound.plain(new, outbound.BODY)
    worded = {line: str(text).strip() or line for line, text in zip(new, said, strict=True)}
    return list(dict.fromkeys(worded.get(line, line) for line in found))


def waits(goal: dict[str, Any]) -> bool:
    """Whether the goal's newest plan names later work, so the goal is not met when its tasks end."""
    if not applies(goal):
        return False
    with db.session(autocommit=True) as conn:
        latest = plans.latest(conn, goal["id"])
    return bool(latest and latest.get("later"))


def nothing_left(goal: dict[str, Any], plan: dict[str, Any] | None) -> bool:
    """Whether the goal's newest plan is a later run's that found nothing left to build: it can be approved,
    writes no task, decides on no issue and names no later work. Only a later run saves such a plan
    (plans.problems refuses an empty plan from any other), and nobody is asked to approve it: the goal goes
    back to work, and its sweep ends it."""
    return bool(
        plan
        and goal.get("status") == "planning"
        and goal.get("plan_approved_at")
        and not goal.get("plan_task_id")
        and plan.get("source") == "planned"
        and not plan.get("drafts")
        and not plan.get("invalid")
        and not plan.get("items")
        and not plan.get("later")
    )


async def start(
    goal: dict[str, Any],
    *,
    plan_again: Callable[..., Awaitable[dict]],
    tasks: Any,
    events: Any,
    issues_of: Callable[[dict], Awaitable[list]],
) -> bool:
    """Starts the run that plans the goal's later work, as Muxxy's own, and sends the goal back to planning.
    Returns whether the goal is planning now. The goal's tasks have ended (sweep.py), so nothing waits on the
    plan but the goal.

    The run starts first, and records itself on the goal. Then the goal moves. A planner that stops in between
    leaves an active goal with a planning task, and the next sweep makes only the move. A run that may not
    start (planning_spend.refusal) leaves the goal as it is.

    Raises:
        PlanError: The run could not start, or no planning run may start for the goal now.
        TrackerError: The goal's tracker could not be read.
        GoalError: The goal's status changed since it was read.
    """
    from meta_harness.planner import plan_review, planning

    def newest() -> dict | None:
        with db.session(autocommit=True) as conn:
            return plans.latest(conn, goal["id"])

    if not goal_moves.replannable(goal):
        return False
    if not goal.get("plan_task_id"):
        latest = await asyncio.to_thread(newest)
        if not latest or not latest.get("later"):
            return False
        await planning.start(
            goal,
            tasks,
            events,
            plan_review.PLANNER,
            note=planning.later_note(),
            issues=await issues_of(goal),
            external_ref=ref(goal["id"], latest["version"]),
            unasked=True,
            later=True,
        )
    await plan_again(goal["id"], plan_review.PLANNER)
    return True
