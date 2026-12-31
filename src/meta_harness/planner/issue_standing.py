"""What moves an open issue with no task next, decided once.

A task has one recorded standing that every page reads (supervisor/standing.py). An issue with no task has only its
hold, and each reader once worked the rest out for itself: whether Muxxy lifts the hold (actions.lifts_itself),
whether anything moves it (stuck.still) and where its card sits (board.column). They disagreed. An issue
its goal's planning run was deciding on read "Queued", in a goal whose line said that nothing in it moved.

So `of` answers from the records alone with one of MOVERS, and with the one sentence a person reads for it. The
needs, the Board, the goal's line, a goal's updates and the MCP's progress read that answer, and none of them reads
the hold to decide it again (tests/planner/test_issue_standing.py).

`lifter` is the part of the answer the hold alone gives: who lifts it, whatever state the goal is in.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from meta_harness import db, outside
from meta_harness import said as plain_words
from meta_harness.planner import (
    aside,
    goal_moves,
    goal_types,
    plan_holds,
    plan_pass,
    planning_spend,
    plans,
    ready,
    splits,
)
from meta_harness.supervisor import failures

# What moves an issue next.
#   planning  a planning run decides on it: the goal's own, or its intake, open or due
#   person    a person's answer, which the goal's needs ask for (`action`)
#   outside   a system outside Muxxy, once it answers (`system`)
#   muxxy     Muxxy tries again itself, at the planner's next pass: to split it, or to make it ready
#   start     the planner's next pass gives it its task
#   issues    the issues it waits on
#   build     Build this plan: its goal only planned
#   goal      its goal, which is paused, stalled, out of budget or still at its document
#   nobody    nothing in the records moves it, which is Muxxy's own fault
PLANNING, PERSON, OUTSIDE, MUXXY = "planning", "person", "outside", "muxxy"
START, ISSUES, BUILD, GOAL, NOBODY = "start", "issues", "build", "goal", "nobody"
MOVERS = (PLANNING, PERSON, OUTSIDE, MUXXY, START, ISSUES, BUILD, GOAL, NOBODY)
# The holds Muxxy tries to lift itself at every level: an issue the release before could not make ready.
TRIED_AGAIN = ("gaps",)
# What a held issue's link carries when Muxxy tries it again itself (with_tries): "", for the planner's next pass.
TRIES_AGAIN = "tries_again_at"


@dataclass(frozen=True)
class Records:
    """What a goal's records say beside its own row and an issue's link. links: the goal's issues by ref. step: what a
    goal being planned waits on (plan_pass.now), "" when it was not read. run and given: the planning run that is
    writing the plan, or that wrote the one waiting for its decision, and the issues it was given."""

    links: Mapping[str, dict[str, Any]] = field(default_factory=dict)
    step: str = ""
    run: str = ""
    given: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Standing:
    """What moves an open issue with no task next (`of`): the mover (MOVERS), the line its card and node show, and the
    whole sentence its panel shows, in `said.served`'s shape. action: the need a person answers (actions.ACTIONS and
    LIFTS). system: the outside system's id. run: the planning run that decides on it, or that wrote its plan.
    waits_for: the open issues it waits on. next_pass: its step is the planner's next pass's to take, so one still
    waiting for it after stuck.AFTER is stuck."""

    mover: str
    says: str
    said: dict[str, Any]
    action: str = ""
    system: str = ""
    run: str = ""
    waits_for: tuple[str, ...] = ()
    next_pass: bool = False

    @property
    def still(self) -> bool:
        """Whether the stuck check (stuck.py) counts it: nothing moves it, its step waits for the planner's next pass,
        or it is a person's to move. The check leaves out each issue a need asks about, so a person's step no need asks
        for counts."""
        return self.mover in (NOBODY, PERSON) or self.next_pass


def lifter(goal: dict[str, Any], link: dict[str, Any]) -> str:
    """Who lifts what holds the issue (MOVERS), from its hold and the kind of goal it is in, whatever state the goal is
    in; "" when nothing holds it, or its parts do its work. An issue that waits for a plan is planned by Muxxy itself
    in a goal that takes in its issues (intake.py), in one that asks nobody (sweep.py) and while the goal is being
    planned. Any other goal's owner presses Plan again."""
    if not link.get("held_reason") or splits.was_split(link):
        return ""
    kind = failures.hold_of(link)
    if kind == "outside":
        return OUTSIDE
    if kind == plan_holds.UNPLANNED:
        itself = goal_types.takes_in(goal) or aside.asks_nobody(goal) or plan_pass.planning(goal)
        return PLANNING if itself else PERSON
    if kind in TRIED_AGAIN or link.get(TRIES_AGAIN) is not None:
        return MUXXY
    if kind == plan_holds.HOLD and plan_holds.awaited(link.get("held_cause")):
        return ISSUES
    return PERSON if _action(link) else NOBODY


def _action(link: dict[str, Any]) -> str:
    """The need that lifts the issue's hold: its own, or the shared one that names every issue its hold holds
    (actions.SHARED_LIFTS). "" when no need asks for it, as for an issue Muxxy filed for itself."""
    from meta_harness.planner import actions  # it reads this module

    lift = actions.lifted_by(link)
    return lift if lift in actions.SHARED_LIFTS else actions.own_lift(link, ())


def of(goal: dict[str, Any], link: dict[str, Any], records: Records | None = None) -> Standing | None:
    """What moves the issue next. None for an issue that has a task, which has a standing of its own, and for one that
    is no open work: it is closed, its goal ended or goes on without it, or its parts do its work."""
    if link.get("task_id") or not open_work(goal, link):
        return None
    from meta_harness.planner import needs  # it reads this module, through actions

    records = records or Records()
    held = lifter(goal, link)
    # A paused goal asks nothing of anyone, so it is what holds every issue it has.
    if not needs.asks_of(goal):
        return _goal(goal, link, held)
    if asked := _asked(goal, link, held, records):
        return asked
    if goal_moves.planned_only(goal):
        return _next(BUILD, link, held, "build")
    if held == OUTSIDE:
        # One that names no system Muxxy knows is only tried again at the planner's next pass.
        system = failures.system_of(link)
        says = outside.waits(system) if system else ""
        return _held(OUTSIDE, link, says=says, system=system, next_pass=not system)
    if goal.get("status") not in ("active", plan_pass.PLANNING_STATUS):
        return _goal(goal, link, held)
    if held == ISSUES:
        return _held(ISSUES, link, waits_for=(plan_holds.awaited(link.get("held_cause")),))
    if held == NOBODY:
        return _held(NOBODY, link, says=plain_words.issue_next("nobody")[0])
    if held == MUXXY:
        return _held(MUXXY, link, itself=True, next_pass=True)
    # A run that was given the issue decides on it, whatever its last plan decided.
    if held == PLANNING or goal.get("status") == plan_pass.PLANNING_STATUS or link["ref"] in records.given:
        return _planned(goal, link, records)
    waits_for = open_waits(link, records.links)
    if waits_for:
        # The planner's next pass gives it a task that waits on them, as it does any issue.
        count = {"issues": "another issue" if len(waits_for) == 1 else f"{len(waits_for)} other issues"}
        return _next(ISSUES, link, held, "issues", count, waits_for=waits_for, next_pass=True)
    return _next(START, link, held, "start", next_pass=True)


def open_work(goal: dict[str, Any], link: dict[str, Any]) -> bool:
    """Whether the issue is work its goal still has to do: open, in a goal that has not ended, not one the goal goes on
    without (aside.py, ready.py), and not one whose parts do its work (splits.py)."""
    if link.get("state") != "open" or goal.get("status") in ("met", "canceled"):
        return False
    if link.get("set_aside") or ready.set_aside(link, goal):
        return False
    return not splits.view(link)["replaced"]


def open_waits(link: dict[str, Any], by_ref: Mapping[str, dict[str, Any]]) -> tuple[str, ...]:
    """The goal's own open issues that this one waits on."""
    return tuple(d for d in link.get("depends_on") or [] if d in by_ref and by_ref[d].get("state") != "closed")


def _asked(goal: dict[str, Any], link: dict[str, Any], held: str, records: Records) -> Standing | None:
    """The standing of an issue a person decides on, whatever its goal is doing: it is not in the status its project
    asks for, it was refused, or a need lifts its hold."""
    from meta_harness.planner import actions

    if ready.waiting(link):
        if ready.unchosen(link):
            return _stated(PERSON, actions.PICKUP_SAID, action=actions.CHOOSE_PICKUP)
        # Its first planning run waits for the choice only while it has no plan (plan_pass.CHOICE).
        plan = None if records.step == plan_pass.CHOICE else {}
        return _stated(PERSON, actions.statuses_said([link], goal, plan), action="choose_issues")
    if link.get("refused_reason"):
        mover = NOBODY if actions.self_filed(link) else PERSON
        return _next(mover, link, held, "refused", action="open_issue" if mover == PERSON else "")
    if held == PERSON:
        return _held(PERSON, link, action=_action(link))
    return None


def _planned(goal: dict[str, Any], link: dict[str, Any], records: Records) -> Standing:
    """The standing of an issue its goal's planning decides on. Once a plan waits for its owner's decision, that
    decision moves it: the plan's own, or the one the next planning run waits for."""
    run = records.run if link["ref"] in records.given else ""
    if records.step == plan_pass.CHOICE:
        return _next(PERSON, link, "", "choice", action="choose_issues")
    if records.step == plan_pass.DECISION:
        return _next(PERSON, link, "", "plan_ready" if run else "plan_first", action="approve_plan", run=run)
    if not plan_pass.planning(goal) and planning_spend.over_budget(goal) is not None:
        return _next(GOAL, link, "", "budget")
    # With no run recorded, the planner's next pass starts one: it opens an intake, or starts the run of an open one.
    due = records.step in plan_pass.NO_RUN or not (plan_pass.planning(goal) or goal.get("plan_task_id"))
    if link.get("held_reason"):
        return _held(PLANNING, link, itself=True, run=run, next_pass=due)
    return _next(PLANNING, link, "", "planning", run=run, next_pass=due)


def _goal(goal: dict[str, Any], link: dict[str, Any], held: str) -> Standing:
    """The standing of an issue whose goal is not running."""
    status = str(goal.get("status") or "")
    words = {"paused": "paused", "budget_exhausted": "budget", "reviewing": "reviewing"}.get(status, "goal")
    return _next(GOAL, link, held, words, {"status": status})


def _next(
    mover: str, link: dict[str, Any], held: str, words: str, facts: dict[str, Any] | None = None, **more: Any
) -> Standing:
    """A standing in its own words (said.ISSUE_NEXT). held: who lifts the issue's hold (lifter). When that is a person,
    or nobody, the hold's own sentence is the one its panel shows, since it says more than its goal's state does. So does
    the reason an issue was refused for."""
    line, text = plain_words.issue_next(words, facts)
    if refused := link.get("refused_reason"):
        return Standing(mover, line, plain_words.served(str(refused)), **more)
    if held in (PERSON, OUTSIDE, ISSUES, NOBODY) and link.get("held_reason"):
        return _held(mover, link, says=line, **more)
    return Standing(mover, line, plain_words.stated(text, link.get("held_reason")), **more)


def _held(mover: str, link: dict[str, Any], *, says: str = "", itself: bool = False, **more: Any) -> Standing:
    """A standing whose sentence is its hold's own (said.HELD). itself: Muxxy lifts the hold, so the sentence says what
    Muxxy does in place of a person's step."""
    served = plain_words.held_served(
        link.get("held_reason"),
        failures.hold_of(link),
        watching=itself,
        repo=link.get("held_repo"),
        cause=link.get("held_cause"),
    ) or plain_words.stated("")
    return Standing(mover, says or _line(served["text"]), served, **more)


def _stated(mover: str, text: str, **more: Any) -> Standing:
    """A standing in a sentence that a need already says."""
    return Standing(mover, _line(text), plain_words.stated(text), **more)


def why_held(link: dict[str, Any], standing: Standing) -> str:
    """The first sentence of what holds the issue, or of why it was refused, for the need about one that nothing moves
    (stuck.py). "" when neither does. What a hold says while Muxxy lifts it is not true of such an issue, so it is said
    as a hold that nobody lifts."""
    if not (link.get("held_reason") or link.get("refused_reason")):
        return ""
    said = _held(MUXXY, link).said if standing.mover == MUXXY else standing.said
    return next(iter(plain_words.sentences(said["text"])), "")


def _line(text: str) -> str:
    """The first sentence of a text without its stop, as a card's line and a graph node's say it."""
    return next(iter(plain_words.sentences(text)), "").rstrip(".")


def with_tries(links: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A goal's links, each held issue Muxxy tries again itself with when it does (TRIES_AGAIN): one too large for a
    run while a split try is left (too_large.tries_left), and one the release before could not make ready. Read once
    where the links are, so the needs and the Board agree. A part of a split is never split again."""
    from meta_harness.supervisor import too_large  # it reads the needs

    parts = {ref for link in links for ref in link.get("split_into") or []}
    found = []
    for link in links:
        kind = failures.hold_of(link) if link.get("state") == "open" and not link.get("task_id") else ""
        split = kind == "size" and link["ref"] not in parts and too_large.tries_left(link["ref"])
        if split or kind in TRIED_AGAIN:
            link = {**link, TRIES_AGAIN: ""}
        found.append(link)
    return found


def read(goal: dict[str, Any], links: Iterable[dict[str, Any]]) -> Records:
    """The goal's records (Records), read for a page that shows its issues. A plan Muxxy approves itself at YOLO waits
    on nobody (yolo.acting)."""
    from meta_harness.planner import yolo  # it reads actions

    by_ref = {link["ref"]: link for link in links}
    if not plan_pass.planning(goal) and not goal.get("plan_task_id"):
        return Records(by_ref)
    step = plan_pass.now(goal)
    if step == plan_pass.DECISION and yolo.acting(goal):
        step = plan_pass.APPROVING
    with db.session(autocommit=True) as conn:
        run, given = ("", frozenset()) if step == plan_pass.STARTING else plans.deciding(conn, goal)
    return Records(by_ref, step, run, given)
