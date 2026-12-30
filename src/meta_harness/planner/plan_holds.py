# Created by Muxxy in run t-54e8bcd6b1aa:run-2 on harness:pi-careful/claude:claude-opus-5-5.

"""Holds of the issues a watching goal's intake could not plan (the design, "The intake").

An intake's plan can still have a problem (plans.problems) once the planner's tries are used: at YOLO after its
planning runs (yolo.py), and at every other level at once, since there nobody else plans it again. One issue's
problem no longer stops the rest. Muxxy takes the parts the problems are about out of the plan, with all that
waits on them (sound.py), and saves the rest as the plan's next version (`go_on`). YOLO approves it, and every
other level asks its owner to. Each issue taken out stays in the goal, held with its problem as the reason.

When no part of the plan is sound, every issue in it is held the same way and the intake ends, so the next
sweep starts an intake for the issues that joined since.

A held issue is planned again only when its text changes (`still_held`, which the sweep asks) or its owner
presses Plan again (`lift`). One exception: a hold for a wait on a name no plan has (`plans.UNKNOWN_WAIT`) lifts once
by itself, since an earlier plan's task may have become an issue since (planning.named_before). If the next plan
holds it for the same problem, it stays held. No sweep plans it otherwise, so a problem the planner cannot fix spends no more
planning runs. When Plan again starts no planning run that plans the issue (`in_run`), the hold goes back on
(`restore`).

An issue held only because it waits on another held issue records that issue as its cause (`HELD_WAIT`), and nobody is
asked about it. It stays held only while that issue is open in the same goal and held for its own plan's problem
(`release_over`). Each sweep asks that of the records before it takes in issues, and so does every lift, so the wait
ends whatever ended it.
"""

import logging
from collections.abc import Iterable
from typing import Any, NamedTuple

import psycopg

from meta_harness import db, said
from meta_harness.planner import copies, goal_types, link_changes, plans, sound, split_rule, splits, store
from meta_harness.planner.tracker import Issue

log = logging.getLogger("meta_harness.planner")

# The kind of hold (failures.HOLDS), and the words its reason starts with (failures reads a hold by them too).
HOLD = "plan_problem"
OPENING = "Muxxy could not plan it: "
# The hold the sweep gives an issue no plan has decided on yet (sweep.py). An issue whose hold Plan again lifted
# may get it before `restore` puts the hold back.
UNPLANNED = "after_plan"
# The cause of an issue held only because it waits on an issue that is held: the cause, then that issue's ref.
HELD_WAIT = "held_wait:"


class Lifted(NamedTuple):
    """A hold as it was when it lifted, so that its event can say why the issue was held and `restore` can put it back
    whole. auto_lifted: whether the sweep had lifted the issue's hold once by itself before (`hold_auto_lifted`)."""

    ref: str
    reason: str | None
    cause: str | None
    auto_lifted: bool


def problems_of(goal: dict[str, Any], plan: dict[str, Any]) -> list[plans.Problem]:
    """The problems the plan has as the intake's plan it is, against the goal's repos now."""
    return plans.problems(
        list(plan.get("drafts") or []),
        goal["repos"],
        list(plan.get("items") or []),
        list(plan.get("issues") or []),
        split_rule.max_parts(),
        intake=True,
    )


def due(goal: dict[str, Any], plan: dict[str, Any] | None) -> bool:
    """Whether Muxxy goes on without the parts of the plan its problems are about: the plan is the one a watching
    goal's open intake wrote, it was not stopped at a limit, and every reason it cannot be approved is a problem
    plans.problems finds. A plan that cannot be approved for another reason, such as a task too large, still
    waits for its owner."""
    from meta_harness.planner import intake  # intake reads HOLD from here

    if plan is None or not goal_types.takes_in(goal) or intake.opened_at(goal) is None:
        return False
    if goal.get("plan_task_id") or intake.starting(goal, plan) or plan.get("stopped_at"):
        return False
    invalid = set(plan.get("invalid") or [])
    found = problems_of(goal, plan)
    return bool(invalid) and bool(found) and invalid <= {p.model for p in found}


def go_on(goal: dict[str, Any], plan: dict[str, Any], who: str, events: Any) -> dict | None:
    """Goes on without the parts of the intake's plan its problems are about: holds their issues, and saves the
    rest as the plan's next version, which is approved as any other. With no part sound, holds every issue of
    the plan and ends the intake. Returns the version saved; None when the intake ended."""
    from meta_harness.planner import intake, planning  # both import the sweep, which reads this module

    found = problems_of(goal, plan)
    part = sound.part(plan, goal["repos"], [(p.names, p.plain) for p in found], hold=True)
    refs = [str(i["ref"]) for i in plan.get("issues") or []]
    kept = {i["ref"] for i in part.issues} if part else set()
    # Why each name is left out, even when no part is sound: an issue held because it waits on a held one says so.
    reach = sound.spread(plan, [(p.names, p.plain) for p in found], hold=True)
    why = reach.why if reach else {}
    reasons = _reasons(plan, found, why)
    causes = _causes(plan, found, why, reach.waits if reach else {})
    changed: list[link_changes.Change] = []
    with db.session(autocommit=True) as conn:
        held = hold(conn, goal["id"], {ref: reasons[ref] for ref in refs if ref not in kept}, causes, changed)
        if part is not None:
            # The new tasks left out with them, for the goal's report (sound.keep). A held issue shows on its card.
            sound.keep(conn, goal["id"], [each for each in part.left_out if each["name"] not in refs])
    link_changes.record(events, changed, who)
    log.info("goal %s: its intake held %s, which its plan's problems are about", goal["id"], ", ".join(held))
    if part is None:
        intake.close(goal["id"])
        return None
    return planning.edit(goal, part.drafts, who, events, part.items, issues=part.issues)


def collected(goal_id: str, plan: dict[str, Any], events: Any) -> dict | None:
    """Goes on from the plan a watching goal's intake run just wrote (`go_on`), below YOLO: there nobody plans it
    again unasked, so the planner's tries are used. YOLO plans it again first (yolo.py). Returns the version
    saved; None when none was."""
    from meta_harness.planner import yolo  # yolo reads the intake, which reads HOLD from here

    with db.session(autocommit=True) as conn:
        goal = store.get(conn, goal_id)
        latest = plans.latest(conn, goal_id)
    if goal.get("autonomy") == yolo.YOLO or latest is None or latest["version"] != plan["version"]:
        return None
    if not due(goal, latest):
        return None
    return go_on(goal, latest, "planner", events)


def _direct(plan: dict[str, Any], found: list[plans.Problem]) -> dict[str, plans.Problem]:
    """The problem about each issue of the plan, or about a task of its split."""
    direct: dict[str, plans.Problem] = {}
    for problem in found:
        for name in problem.names:
            direct.setdefault(name, problem)
    for item in plan.get("items") or []:
        if item["decision"] == plans.SPLIT:
            named = next((direct[d] for d in item["replaced_by"] if d in direct), None)
            if named:
                direct.setdefault(item["ref"], named)
    return direct


def _reasons(plan: dict[str, Any], found: list[plans.Problem], why: dict[str, str]) -> dict[str, str]:
    """Why each issue of the plan is held: the problem about it, or about a task of its split; else why the
    sound part went on without it; else the plan's first problem."""
    direct = _direct(plan, found)
    first = _plain(found[0]) if found else ""
    return {
        str(i["ref"]): reason((_plain(direct[i["ref"]]) if i["ref"] in direct else "") or why.get(i["ref"]) or first)
        for i in plan.get("issues") or []
    }


def _plain(problem: plans.Problem) -> str:
    """What a held issue's reason says of its problem: a wait on an unknown name names it, and never the issue
    that waits, whose card it is on (said.PLAN_WAIT_UNKNOWN). Any other problem is as the plan says it."""
    if isinstance(problem, plans.UnknownWait) and problem.wait:
        return said.PLAN_WAIT_UNKNOWN.format(name=problem.wait)
    return problem.plain


def _causes(
    plan: dict[str, Any], found: list[plans.Problem], why: dict[str, str], waits: dict[str, str] | None = None
) -> dict[str, str]:
    """The cause each held issue's problem has (`plans.cause_of`), chosen as `_reasons` chooses its words. An
    issue held only because it waits on a held issue has that wait (`HELD_WAIT`); one held for another reason the
    sound part went on without it has none. waits: each such issue with the one it waits on (sound.Sound)."""
    direct = _direct(plan, found)
    first = plans.cause_of(found[0]) if found else ""
    return {
        str(i["ref"]): plans.cause_of(direct[i["ref"]])
        if i["ref"] in direct
        else (HELD_WAIT + (waits or {})[i["ref"]] if i["ref"] in (waits or {}) else "" if why.get(i["ref"]) else first)
        for i in plan.get("issues") or []
    }


def reason(problem: str) -> str:
    """The reason a held issue records: the opening, then the problem's first sentence."""
    first = (said.sentences(problem) or [problem])[0].strip().rstrip(".")
    return f"{OPENING}{first}."


def problem(held_reason: str | None) -> str:
    """The problem a held issue's reason names, as a clause that follows a colon; empty when it names none."""
    words = str(held_reason or "").removeprefix(OPENING).strip().rstrip(".").strip()
    if not words:
        return ""
    return words[0].lower() + words[1:] if words[1:2].islower() else words


def hold(
    conn: psycopg.Connection,
    goal_id: str,
    reasons: dict[str, str],
    causes: dict[str, str] | None = None,
    changed: list[link_changes.Change] | None = None,
) -> list[str]:
    """Holds each issue for its reason, and records its cause when it has one. Leaves an issue with a task, one removed from the goal and one split.
    Returns the refs held. changed: gets what this changed of each link, for the caller to record once it is saved
    (link_changes.record)."""
    done = []
    with conn.transaction():
        for ref, why in reasons.items():
            with link_changes.noting(conn, ref, changed):
                made = conn.execute(
                    "UPDATE planner.issue_link SET held_kind = %s, held_reason = %s, held_system = NULL, "
                    "held_fix_at = NULL, held_text_hash = NULL, held_cause = %s WHERE ref = %s AND goal_id = %s "
                    "AND task_id IS NULL AND NOT dropped AND split_into IS NULL",
                    (HOLD, why, (causes or {}).get(ref) or None, ref, goal_id),
                )
            if made.rowcount:
                done.append(ref)
    return done


def awaited(cause: str | None) -> str:
    """The ref of the held issue a hold with this cause waits on (`HELD_WAIT`); empty for any other cause. Only a
    `plan_problem` hold's cause says what holds the issue now: another kind of hold leaves the last one in its column."""
    return cause.removeprefix(HELD_WAIT) if cause and cause.startswith(HELD_WAIT) else ""


def _lift(conn: psycopg.Connection, goal_id: str, refs: list[str], by_itself: bool = False) -> list[Lifted]:
    """Lifts the hold of each of these issues that the goal holds open, with no task, for its plan's problem. Returns
    each hold it lifted, as it was. by_itself: the sweep lifts it unasked, which it does once (`hold_auto_lifted`)."""
    rows = conn.execute(
        "WITH was AS (SELECT ref, held_reason, held_cause, hold_auto_lifted FROM planner.issue_link "
        "WHERE ref = ANY(%s) AND goal_id = %s AND held_kind = %s AND state = 'open' AND task_id IS NULL "
        "AND NOT dropped ORDER BY ref FOR UPDATE) "
        "UPDATE planner.issue_link AS link SET held_kind = NULL, held_reason = NULL, held_text_hash = NULL, "
        "held_cause = NULL, hold_auto_lifted = %s FROM was WHERE link.ref = was.ref "
        "RETURNING was.ref, was.held_reason, was.held_cause, was.hold_auto_lifted",
        (refs, goal_id, HOLD, by_itself),
    ).fetchall()
    return [Lifted(*row) for row in rows]


def lift(conn: psycopg.Connection, goal_id: str, ref: str, by_itself: bool = False) -> list[Lifted]:
    """Lifts the issue's hold, so the next intake plans it, with the hold of each issue whose wait that ends
    (`release_over`). Returns every hold it lifted, the issue's own first. Returns none, changing nothing, unless the
    goal holds the issue open, with no task, for its plan's problem. by_itself: as `_lift` says."""
    with conn.transaction():
        own = _lift(conn, goal_id, [ref], by_itself)
        return [*own, *release_over(conn, goal_id)] if own else []


def release_over(conn: psycopg.Connection, goal_id: str) -> list[Lifted]:
    """Lifts the hold of each of the goal's issues that waits on a held issue (`HELD_WAIT`) once that wait is over: the
    issue it waits on is no longer one the goal holds open for its plan's problem. It may have closed, been removed or
    moved to another goal, or its own hold may have lifted. An issue freed here ends the wait of those that wait on it,
    so this looks again until it frees none. Returns every hold it lifted."""
    freed: list[Lifted] = []
    with conn.transaction():
        while found := _lift(conn, goal_id, _waits_over(conn, goal_id)):
            freed += found
    return freed


def _waits_over(conn: psycopg.Connection, goal_id: str) -> list[str]:
    """The goal's issues held for a wait on an issue the goal does not hold open for its plan's problem now."""
    rows = conn.execute(
        "SELECT waiter.ref FROM planner.issue_link AS waiter WHERE waiter.goal_id = %s AND waiter.held_kind = %s "
        "AND starts_with(waiter.held_cause, %s) AND NOT EXISTS (SELECT 1 FROM planner.issue_link AS awaited "
        "WHERE awaited.ref = substr(waiter.held_cause, %s) AND awaited.goal_id = waiter.goal_id "
        "AND awaited.state = 'open' AND NOT awaited.dropped AND awaited.held_kind = %s)",
        (goal_id, HOLD, HELD_WAIT, len(HELD_WAIT) + 1, HOLD),
    ).fetchall()
    return [ref for (ref,) in rows]


def release_ended(goal_id: str, events: Any) -> None:
    """Frees each of the goal's issues whose wait on a held issue is over (`release_over`), whatever ended it. The sweep
    calls this before it takes in issues, so the same sweep asks for a plan of each."""
    with db.session(autocommit=True) as conn:
        freed = release_over(conn, goal_id)
    for hold in freed:
        log.info("goal %s: %s waits on no held issue now, so its intake plans it again", goal_id, hold.ref)
    record(events, goal_id, freed, "planner")


def record(events: Any, goal_id: str, lifted: Iterable[Lifted], who: str) -> None:
    """Sends an `issue_released` event for each hold that lifted. Called once the write is saved and no `restore` can
    follow, so no event names an issue that is still held."""
    for hold in lifted:
        events.emit(
            "issue_released",
            {"ref": hold.ref, "goal_id": goal_id, "held_reason": hold.reason},
            actor=who,
            tags={"goal_id": goal_id},
        )


def restore(
    conn: psycopg.Connection,
    goal_id: str,
    lifted: Iterable[Lifted],
    changed: list[link_changes.Change] | None = None,
) -> list[str]:
    """Puts back the holds Plan again lifted (`lift`) when no planning run started for the issue, each with its reason
    and cause. Without them, the next sweep would show the issues as being planned, and their owner would lose the
    reason and the Plan again button. They go back together, so no sweep finds an issue held for a wait on one that is
    not held yet. Leaves an issue that got a task, left the goal, was split or took another hold meanwhile. The next
    sweep takes the hash of its text again (`still_held`). Returns the refs whose hold is back. changed: as `hold`
    takes it. A page or a pass may have read the issue while its hold was lifted, so each hold that is back has its
    event."""
    back = []
    with conn.transaction():
        for hold in lifted:
            with link_changes.noting(conn, hold.ref, changed):
                done = conn.execute(
                    "UPDATE planner.issue_link SET held_kind = %s, held_reason = %s, held_cause = %s, "
                    "hold_auto_lifted = %s, held_system = NULL, held_fix_at = NULL, held_text_hash = NULL "
                    "WHERE ref = %s AND goal_id = %s AND task_id IS NULL AND NOT dropped "
                    "AND split_into IS NULL AND (held_kind IS NULL OR held_kind = %s)",
                    (HOLD, hold.reason, hold.cause, hold.auto_lifted, hold.ref, goal_id, UNPLANNED),
                )
            if done.rowcount:
                back.append(hold.ref)
    return back


def in_run(conn: psycopg.Connection, goal_id: str, ref: str) -> bool:
    """Whether the goal's planning run in flight was given the issue. A run another intake started before Plan
    again lifted the hold was not, and neither was one whose intake had more issues than it plans at once, so
    the hold goes back on (`restore`)."""
    if not store.get(conn, goal_id).get("plan_task_id"):
        return False
    return ref in {str(issue.get("ref") or "") for issue in plans.plan_issues(conn, goal_id)}


def kept(ref: str) -> str:
    """What Plan again says when no planning run started, so the issue stays on hold."""
    return f"{splits.short(ref)} stays on hold. Press Plan again once a planning run can start."


def still_held(goal_id: str, issue: Issue, events: Any) -> bool:
    """Whether an issue the sweep found held here stays held. The first sweep after the hold keeps a hash of the
    issue's text. Once the text no longer has it, the hold lifts and the sweep goes on as for any issue no plan
    decided on, which an intake plans. Each hold that lifts here, a waiting issue's too, has its event (`record`)."""
    now = copies.text_hash(issue.title, issue.body)
    with db.session(autocommit=True) as conn, conn.transaction():
        row = conn.execute(
            "SELECT held_text_hash, held_cause, hold_auto_lifted FROM planner.issue_link "
            "WHERE ref = %s AND goal_id = %s AND held_kind = %s FOR UPDATE",
            (issue.ref, goal_id, HOLD),
        ).fetchone()
        if row is None:
            return False
        if row[1] == plans.UNKNOWN_WAIT and not row[2]:
            why = "was held for a wait no plan had"
            lifted = lift(conn, goal_id, issue.ref, by_itself=True)
        elif row[0] is None:
            conn.execute(
                "UPDATE planner.issue_link SET held_text_hash = %s WHERE ref = %s AND goal_id = %s",
                (now, issue.ref, goal_id),
            )
            return True
        elif row[0] == now:
            return True
        else:
            why = "changed"
            lifted = lift(conn, goal_id, issue.ref)
    log.info("goal %s: %s %s, so its intake plans it again", goal_id, issue.ref, why)
    record(events, goal_id, lifted, "planner")
    return False


def note(ref: str) -> str:
    """The change a planning run is asked to take in once its owner pressed Plan again on the issue."""
    return f"Plan {splits.short(ref)} again, which Muxxy could not plan before."
