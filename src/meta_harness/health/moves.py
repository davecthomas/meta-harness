"""The moves a sysadmin is offered on a problem's card, and the one recommended (docs/technical-design.md).

The card draws its moves in one fixed order, so a button is always where the sysadmin last saw it, and fills the
one recommended. The planner picks it here from the problem's own facts and how Muxxy's earlier fixes ended, says
the facts it picked from (`why`), and names where the problem stands to match (`standing`), so the badge, the
filled button and the sentence under them never disagree.

A move is something a button does in full. Filing a defect's issue is its fix too: the issue gets System health's
label, and the Self-healing system goal fixes it, unless the problem waits for a sysadmin (store.auto_hold). Then
SEND gives it the label. Reading is never a move: the logs stay on the card, beside what a service logged.
"""

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import psycopg

from meta_harness.health import policy, rules

# The moves, with what each button does, in the order the card draws them.
MOVES = {
    "send": "Give its issue System health's label, so the goal that watches the label fixes it.",
    "file_issue": "File its issue in the tracker, with System health's label unless it waits for a sysadmin.",
    "dismiss": "Stop suggesting a fix for it, for the time picked.",
    "undismiss": "Undo its dismissal.",
}
# Sightings in a day at which a normal defect matters as much as a high one.
LOUD_PER_DAY = 20
# How much a problem must need a fix before a fix is recommended over letting it go: a normal defect seen 4 times
# in a day.
WORTH_FIXING = Decimal("0.5")
# Fixes of one problem that did not hold, after which a person fixes it: SEND is not recommended.
FAILED_FIXES = 2
# Fixes checked across the deployment, past which a record of fixes that rarely hold sends a fix to a person too.
KNOWN_FIXES = 4
# The share of Muxxy's fixes that must hold for SEND to be recommended on a normal defect.
HOLDS = Decimal("0.3")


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


def cleared(problem: dict[str, Any]) -> bool:
    """Whether the check of the problem's code found no fault in Muxxy (health/assess.py)."""
    return (problem.get("check") or {}).get("verdict") == rules.NOT_A_BUG


def times(count: int) -> str:
    """A count as people say it: once, twice, 3 times."""
    return {1: "once", 2: "twice"}.get(count, f"{count} times")


def pick(problem: dict[str, Any], offered: list[str], fixes: Record) -> str:
    """The move recommended among those offered. Filing its issue when it needs a fix; sending a held one to the
    Self-healing system goal when it needs a fix and Muxxy's fixes of it hold (no fixes of it that did not hold, and
    no deployment whose fixes rarely hold on a normal defect); letting it go when it hardly happens, when a held
    one's fixes do not hold, or when the check of its code found no fault (health/assess.py)."""
    needed = need(problem) >= WORTH_FIXING and not cleared(problem)
    trusted = failed_here(problem) < FAILED_FIXES and (
        problem["priority"] == rules.HIGH or fixes.tried < KNOWN_FIXES or fixes.chance >= HOLDS
    )
    for move, fits in (
        ("send", needed and trusted),
        ("file_issue", needed),
        ("dismiss", True),
        ("undismiss", True),
        ("file_issue", True),
        ("send", True),
    ):
        if fits and move in offered:
            return move
    return ""


def why(first: str, problem: dict[str, Any], fixes: Record) -> str:
    """The facts the recommended move was picked from, in a sentence or two."""
    from meta_harness.health import store

    day = int((problem.get("counts") or {}).get("day") or 0)
    week = int((problem.get("counts") or {}).get("week") or 0)
    failed = failed_here(problem)
    if first == "dismiss" and need(problem) < WORTH_FIXING:
        if not day:
            return "It has not happened in the last day."
        return f"It happened {times(day)} in the last day, too seldom to start a fix."
    if day:
        seen = f"It happened {times(day)} in the last day."
    else:
        # A high defect stays high for a day after it goes quiet: the week says why it still needs a fix.
        seen = f"It is high priority: it happened {times(week)} in the last week."
    if first == "file_issue":
        if store.pattern(problem):
            return f"{seen} Many tasks ended this way, so it needs a person to fix it."
        if failed >= FAILED_FIXES:
            return f"{seen} {failed} of Muxxy's fixes of it did not hold, so a sysadmin decides on its fix."
        if problem.get("held"):
            return f"{seen} It waits for a sysadmin, so its issue gets no label."
        return f"{seen} Its issue gets System health's label, so the goal that watches the label fixes it."
    if first == "send":
        held = (
            f"Muxxy's fixes held {fixes.held} of {fixes.tried} times."
            if fixes.tried
            else "None of Muxxy's fixes has been checked yet."
        )
        again = " Its last fix did not hold." if failed else ""
        hit = f" It hit {len(problem.get('tasks') or [])} tasks this week." if foundational(problem) else ""
        return f"{seen}{hit} {held}{again}"
    if first == "dismiss" and cleared(problem):
        return f"{seen} Muxxy checked its code and found no fault."
    if first == "dismiss":
        # It needs a fix, and Muxxy's fixes of it do not hold (pick): a sysadmin decides whether to send it again.
        if failed >= FAILED_FIXES:
            return f"{seen} {failed} of Muxxy's fixes of it did not hold, so a sysadmin decides on its fix."
        return f"{seen} Muxxy's fixes held {fixes.held} of {fixes.tried} times, so a sysadmin decides on its fix."
    return ""


# What a suggested problem's badge says, by the move recommended: the badge agrees with the filled button, and the
# buttons' text stays the same on every card.
STANDING = {"file_issue": "Suggested for an issue", "dismiss": "Watching"}
# A failure the work stands on: a high defect, no pattern, that named this many tasks in the week. Its badge says
# Fix first.
STOPS_TASKS = 3
FIX_FIRST = "Fix first"


def foundational(problem: dict[str, Any]) -> bool:
    """Whether the problem is a failure other work stands on: high, Muxxy's own defect, and naming several tasks."""
    from meta_harness.health import store

    return (
        problem.get("priority") == rules.HIGH
        and problem.get("kind") == rules.DEFECT
        and not store.pattern(problem)
        and len(problem.get("tasks") or []) >= STOPS_TASKS
    )


def standing(problem: dict[str, Any], first: str) -> str:
    """Where a suggested problem stands, as its badge says it; "" for any other state, whose badge says its state."""
    if problem.get("state") != rules.SUGGESTED:
        return ""
    if first == "file_issue" and foundational(problem):
        return FIX_FIRST
    return STANDING.get(first, "")


def rank(problem: dict[str, Any], fixes: Record) -> None:
    """Puts the problem's moves in the card's order and picks the one recommended, with why and the badge to match.
    problem: as the Health page shows it, after store.final."""
    offered = [b for b in MOVES if b in problem["buttons"]]
    problem["buttons"] = offered + [b for b in problem["buttons"] if b not in MOVES]
    if policy.watching(problem):
        problem.update(recommended="", why_first="", standing="Watching")
        return
    first = pick(problem, offered, fixes)
    # One move alone needs no reason.
    problem["recommended"] = first
    problem["why_first"] = why(first, problem, fixes) if len(offered) > 1 else ""
    problem["standing"] = standing(problem, first)
