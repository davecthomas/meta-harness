"""The moves a sysadmin is offered on a problem's card, best first (docs/technical-design.md, Ranked moves).

A card's buttons were a fixed list for its state, the same for a defect that fails every task today as for one
seen twice last week. So the planner ranks them here, as the Task Manager ranks a task's moves
(supervisor/moves.py): each move gets the chance that it is the right one, from the problem's own facts and from
how Muxxy's earlier fixes ended, and the card draws them in that order with the first as the recommended one.
The same facts always give the same order, and the card says the facts the order came from (`why`).

A move is something a button does in full, and says what it may spend. Reading is never a move: the logs stay
on the card, beside what a service logged, and are never ranked.
"""

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import psycopg

from meta_harness.health import rules

# The moves, with what each button does.
MOVES = {
    "fix_it": "File its issue when it has none, then start a goal that fixes it in Muxxy's own repo.",
    "file_issue": "File its issue in the tracker, and start nothing.",
    "dismiss": "Stop suggesting a fix for it, for the time picked.",
    "undismiss": "Undo its dismissal.",
}
# Sightings in a day at which a normal defect matters as much as a high one.
LOUD_PER_DAY = 20
# How much a filed issue with no fix started is worth, beside the fix it leads to: always less, so Fix it, which
# files too, comes before it.
TRACKED = Decimal("0.6")
# How much letting a problem go is worth when it needs no fix: less than a fix that holds, so an even chance of a
# fix wins over dismissing a defect that still happens.
LET_GO = Decimal("0.4")


@dataclass(frozen=True)
class Record:
    """How Muxxy's fixes ended so far in this deployment. held: verified a day after their deploy. tried: those,
    with every one that came back or whose goal ended with nothing merged."""

    held: int = 0
    tried: int = 0

    @property
    def chance(self) -> Decimal:
        """The chance the next fix holds: the share that held, starting from even odds while few are known."""
        return Decimal(self.held + 1) / Decimal(self.tried + 2)


def record(conn: psycopg.Connection) -> Record:
    """Reads how Muxxy's fixes ended, from the problems kept."""
    row = conn.execute(
        "SELECT count(*) FILTER (WHERE state = %s), "
        "count(*) FILTER (WHERE state <> %s AND (regressed_count > 0 OR goal_ended_id IS NOT NULL)) "
        "FROM planner.health_problem",
        (rules.VERIFIED, rules.VERIFIED),
    ).fetchone()
    held, failed = row or (0, 0)
    return Record(held=int(held or 0), tried=int(held or 0) + int(failed or 0))


def failed_here(problem: dict[str, Any]) -> int:
    """How many fixes of this problem did not hold: each return after a deploy, and a goal that ended with none."""
    return int((problem.get("regressed") or {}).get("count") or 0) + (1 if problem.get("goal_ended") else 0)


def need(problem: dict[str, Any]) -> Decimal:
    """How much the problem needs a fix, from 0 to 1: a high defect fully, a normal one by how often it happened in
    the last day, and one that went quiet for a day hardly at all."""
    if problem["priority"] == rules.HIGH:
        return Decimal(1)
    day = int((problem.get("counts") or {}).get("day") or 0)
    if day == 0:
        return Decimal("0.1")
    return min(Decimal(1), Decimal("0.3") + Decimal(day) / LOUD_PER_DAY)


def chances(problem: dict[str, Any], fixes: Record) -> dict[str, Decimal]:
    """The chance each move is the right one for the problem now. A fix: that it holds, halved for each of this
    problem's fixes that did not, times how much the problem needs one. Filing alone: a share of that. A dismissal:
    that the problem needs none."""
    needed = need(problem)
    fix = fixes.chance / (2 ** failed_here(problem)) * needed
    return {
        "fix_it": fix,
        "file_issue": fix * TRACKED,
        "dismiss": (1 - needed) * LET_GO,
        "undismiss": Decimal(0),
    }


def why(first: str, problem: dict[str, Any], fixes: Record) -> str:
    """The facts the first move was chosen from, in a sentence or two."""
    day = int((problem.get("counts") or {}).get("day") or 0)
    week = int((problem.get("counts") or {}).get("week") or 0)
    if day:
        seen = f"It happened {day} times in the last day."
    elif problem["priority"] == rules.HIGH and first != "dismiss":
        # A high defect stays high for a day after it goes quiet: the week says why a fix still comes first.
        seen = f"It is high priority: it happened {week} times in the last week."
    else:
        seen = "It has not happened in the last day."
    failed = failed_here(problem)
    held = (
        f"Muxxy's fixes held {fixes.held} of {fixes.tried} times."
        if fixes.tried
        else "None of Muxxy's fixes has been checked yet."
    )
    if first == "dismiss":
        again = f" {failed} of its fixes did not hold." if failed else ""
        return f"{seen}{again}"
    if first in ("fix_it", "file_issue"):
        again = " Its last fix did not hold." if failed else ""
        return f"{seen} {held}{again}"
    return ""


def rank(problem: dict[str, Any], fixes: Record, fix_most: Decimal) -> None:
    """Orders the problem's buttons best first, and says which is recommended, why, and what each may spend.
    problem: as the Health page shows it, after store.final. fix_most: the most one fix may spend."""
    scored = chances(problem, fixes)
    offered = [b for b in problem["buttons"] if b in MOVES]
    ordered = sorted(offered, key=lambda b: -scored[b])
    problem["buttons"] = ordered + [b for b in problem["buttons"] if b not in MOVES]
    first = ordered[0] if ordered else ""
    # One move offered alone needs no reason for coming first.
    problem["recommended"] = first if len(ordered) > 1 else ""
    problem["why_first"] = why(first, problem, fixes) if len(ordered) > 1 else ""
    problem["spends"] = {"fix_it": f"up to ${fix_most:,.0f}"} if "fix_it" in ordered or problem.get("fix_off") else {}
    from meta_harness.health import store

    problem["fix_label"] = store.fix_label(problem)
