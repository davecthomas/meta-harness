"""The moves a sysadmin is offered on a problem's card, and the one recommended (docs/technical-design.md).

The card draws its moves in one fixed order, so a button is always where the sysadmin last saw it, and fills the
one recommended. The planner picks it here from the problem's own facts and how Muxxy's earlier fixes ended, says
the facts it picked from (`why`), and names where the problem stands to match (`standing`), so the badge, the
filled button and the sentence under them never disagree.

A move is something a button does in full. Its button names no amount: what a fix may spend is the task
policy's goal limit, a setting, shown where it is set. Reading is never a move: the logs stay on the card, beside
what a service logged.
"""

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import psycopg

from meta_harness.health import rules

# The moves, with what each button does, in the order the card draws them.
MOVES = {
    "fix_it": "File its issue when it has none, then start a goal that fixes it in Muxxy's own repo.",
    "file_issue": "File its issue in the tracker, for a person to fix, and start nothing.",
    "dismiss": "Stop suggesting a fix for it, for the time picked.",
    "undismiss": "Undo its dismissal.",
}
# Sightings in a day at which a normal defect matters as much as a high one.
LOUD_PER_DAY = 20
# How much a problem must need a fix before a fix is recommended over letting it go: a normal defect seen 4 times
# in a day.
WORTH_FIXING = Decimal("0.5")
# Fixes of one problem that did not hold, after which a person fixes it: the next is filed, not started.
FAILED_FIXES = 2
# Fixes checked across the deployment, past which a record of fixes that rarely hold sends a fix to a person too.
KNOWN_FIXES = 4
# The share of Muxxy's fixes that must hold for it to start the next one on a normal defect.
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


def times(count: int) -> str:
    """A count as people say it: once, twice, 3 times."""
    return {1: "once", 2: "twice"}.get(count, f"{count} times")


def pick(problem: dict[str, Any], offered: list[str], fixes: Record) -> str:
    """The move recommended among those offered. A fix when the problem needs one and Muxxy's fixes of it hold;
    filing it for a person when it needs a fix Muxxy should not start (a pattern across tasks, fixes of it that did
    not hold, or a deployment whose fixes rarely hold on a normal defect); letting it go when it hardly happens."""
    needed = need(problem) >= WORTH_FIXING
    trusted = failed_here(problem) < FAILED_FIXES and (
        problem["priority"] == rules.HIGH or fixes.tried < KNOWN_FIXES or fixes.chance >= HOLDS
    )
    for move, fits in (
        ("fix_it", needed and trusted),
        ("file_issue", needed),
        ("dismiss", True),
        ("undismiss", True),
        ("file_issue", True),
        ("fix_it", True),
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
    if first == "dismiss":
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
            return f"{seen} {failed} of Muxxy's fixes of it did not hold, so a person fixes it."
        return f"{seen} Muxxy's fixes held {fixes.held} of {fixes.tried} times, so a person fixes it."
    if first == "fix_it":
        held = (
            f"Muxxy's fixes held {fixes.held} of {fixes.tried} times."
            if fixes.tried
            else "None of Muxxy's fixes has been checked yet."
        )
        again = " Its last fix did not hold." if failed else ""
        hit = f" It hit {len(problem.get('tasks') or [])} tasks this week." if foundational(problem) else ""
        return f"{seen}{hit} {held}{again}"
    return ""


# What a suggested problem's badge says, by the move recommended: the badge agrees with the filled button, and the
# buttons' text stays the same on every card.
STANDING = {"fix_it": "Suggested for a fix", "file_issue": "Suggested for an issue", "dismiss": "Watching"}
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
    if first == "fix_it" and foundational(problem):
        return FIX_FIRST
    return STANDING.get(first, "")


def rank(problem: dict[str, Any], fixes: Record) -> None:
    """Puts the problem's moves in the card's order and picks the one recommended, with why and the badge to match.
    problem: as the Health page shows it, after store.final."""
    from meta_harness.health import store

    offered = [b for b in MOVES if b in problem["buttons"]]
    problem["buttons"] = offered + [b for b in problem["buttons"] if b not in MOVES]
    first = pick(problem, offered, fixes)
    # A problem Muxxy fixes on its own asks nothing of the sysadmin, so no button is filled; its card says what Muxxy
    # does next (store.next_step). Every other card that offers a move fills one; one move alone needs no reason.
    on_its_own = (problem.get("auto_start") or {}).get("state") == "starts"
    problem["recommended"] = "" if on_its_own else first
    problem["why_first"] = why(first, problem, fixes) if len(offered) > 1 and not on_its_own else ""
    problem["standing"] = standing(problem, first)
    problem["fix_label"] = store.fix_label(problem)
