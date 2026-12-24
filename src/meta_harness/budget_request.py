"""A task held for budget, as a request: how much more it asks for, and why.

A task short of budget before a run holds and says so in its status reason (the RunTask workflow's `_grant`).
The reason is a sentence for a person. This module is the one place that writes that sentence and reads it
back, so the Task API can serve the same hold as numbers (`budget_request` on a task that waits on budget) and
the console can offer the amount in one click instead of leaving the operator to work it out. A test holds
the two directions together: what `hold_reason` writes, `parse` reads.

A hold asks a person to raise one budget: the task's own spend limit, or its goal's budget. Raising the other
does not help, and on a parallel hold raising the task's limit asks more of the goal. `held_for` reads which one
from the reason, so every sentence that names the budget names the same one.
"""

import re
from collections.abc import Iterable
from decimal import ROUND_CEILING, Decimal
from typing import Any

from meta_harness import display

# An amount as `usd` writes it: "$1,234.50", "-$5.00", or as older reasons wrote it, "$1234.50" or "$-5.00".
_AMOUNT = r"(-?\$-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)"
# The last sentence of a hold before a task's parallel first runs. Each run's share is an equal part of the
# task's spend limit, so a higher limit makes each share bigger and asks more of the goal.
SHARES_GROW = (
    "Raising the task's spend limit makes each run's share bigger, so only raising the goal's budget starts the runs"
)
_HOLD = re.compile(
    rf"^(?P<what>.+?) needs about {_AMOUNT}, and (?P<why>.+)\. "
    r"Raise (?:the goal's budget|the task's spend limit), or end the task"
    rf"(?P<parallel>\. {re.escape(SHARES_GROW)})?$",
    re.DOTALL,
)
_TASK_WHY = re.compile(rf"^the task has {_AMOUNT} left of its {_AMOUNT} spend limit$")
# What follows the goal's sentence when part of why is money held for runs under way: its own sentence.
_HELD = rf"(?:\. {_AMOUNT} is held for runs under way)?"
_GOAL_WHY = re.compile(
    rf"^goal (?P<goal>\S+) has spent {_AMOUNT} of its {_AMOUNT} budget, which leaves {_AMOUNT} "
    r"for each of its (?P<running>\d+) running tasks" + _HELD + "$"
)
# The goal's sentence of a hold before a task's parallel first runs: what the whole goal has left, said once.
_GOAL_LEFT_WHY = re.compile(
    rf"^goal (?P<goal>\S+) has {_AMOUNT} left of its {_AMOUNT} budget"
    rf"(?:, after {_AMOUNT} held for its other tasks' runs)?$"
)
# The least a request asks for: a raise of cents would hold the task again at its next run.
LEAST_ADD_USD = Decimal(1)


def usd(amount: Any) -> str:
    """An amount as a hold's reason writes it, in en-US whatever the Advanced setting locale says, since `parse`
    reads the reason back. The console writes each amount in it in the viewer's locale (display.ts moneyText)."""
    return display.money(amount, locale=display.DEFAULT_LOCALE)


# The least a run may be given: less would end before it did anything.
MIN_RUN_USD = Decimal("0.10")


def room(share: Decimal | None, need: Decimal) -> bool:
    """Whether a goal has room for a task's next run: its share for the task covers what that run needs, and never less
    than MIN_RUN_USD. share: None for a goal with no budget (GoalBudget.share). need: what the task's last run of that
    kind cost."""
    return share is None or share >= max(need, MIN_RUN_USD)


def last_cost(runs: Iterable[tuple[str | None, Any]], kind: str) -> Decimal:
    """What a run of this kind (task, review or fix) is likely to need: what the last run of that kind cost, or nothing
    when there was none. runs: each run's tier and cost, oldest first. A tier that names no review or fix is a coding
    run's."""
    same = [cost for tier, cost in runs if (tier if tier in ("review", "fix") else "task") == kind]
    return Decimal(str(same[-1] or 0)) if same else Decimal(0)


def _amount(written: str) -> Decimal:
    """An amount `_AMOUNT` matched, as a number."""
    return Decimal(written.replace("$", "").replace(",", ""))


def task_why(left: Any, limit: Any) -> str:
    """Why a run cannot start for the task's own spend limit."""
    return f"the task has {usd(left)} left of its {usd(limit)} spend limit"


def goal_why(goal_id: str, spent: Any, max_usd: Any, share: Any, running: int, granted: Any = "0") -> str:
    """Why a run cannot start for the goal's budget, shared among the goal's running tasks. granted: what the
    goal holds for its other tasks' runs under way, which is said when it is part of why."""
    why = (
        f"goal {goal_id} has spent {usd(spent)} of its {usd(max_usd)} budget, which "
        f"leaves {usd(share)} for each of its {running} running tasks"
    )
    return f"{why}. {usd(granted)} is held for runs under way" if Decimal(str(granted or 0)) > 0 else why


def goal_left_why(goal_id: str, max_usd: Any, left: Any, granted: Any = "0") -> str:
    """Why a task's parallel first runs cannot start for the goal's budget: what the whole goal has left once
    what it holds for its other tasks' runs is taken off (granted). It is said once, as the goal's: it is not an
    equal share of each running task, as goal_why says for one run."""
    why = f"goal {goal_id} has {usd(left)} left of its {usd(max_usd)} budget"
    return f"{why}, after {usd(granted)} held for its other tasks' runs" if Decimal(str(granted or 0)) > 0 else why


def held_for(reason: str | None) -> str:
    """Which one budget a hold asks a person to raise, read from its reason: "task" for the task's own spend
    limit, "goal" for its goal's budget. The one rule for it: the supervisor's decision and diagnosis read it, and
    the Task API serves the same `for` (parse) to the page's panel and to Needs you. A reason no hold wrote names
    the goal's budget, which the Task Manager never raises or ends by itself."""
    return "task" if (parse(reason) or {}).get("for") == "task" else "goal"


def for_goal(why: str) -> bool:
    """Whether the hold is for the goal's budget, not the task's spend limit."""
    return why.startswith("goal ")


def hold_reason(what: str, need: Any, why: str, parallel: bool = False) -> str:
    """The status reason of a task held for budget: what the run needs, why it cannot have it, and the two
    answers. parallel: the run is one of the task's parallel first runs, held for the goal's budget. The reason
    then says that only a raise of the goal's budget starts them, since a raise of the task's own limit makes
    each run's share bigger."""
    raise_what = "the goal's budget" if for_goal(why) else "the task's spend limit"
    reason = f"{what} needs about {usd(need)}, and {why}. Raise {raise_what}, or end the task"
    return f"{reason}. {SHARES_GROW}" if parallel else reason


def parse(reason: str | None) -> dict[str, Any] | None:
    """A budget hold's status reason as a request, or None for any other text.

    For the task's spend limit: `for` "task", what the run is (`what`), what it needs (`needs_usd`), what the
    task has left and its limit (`left_usd`, `limit_usd`), and the request itself: `add_usd`, enough for the
    run in whole dollars and at least LEAST_ADD_USD, and `to_usd`, the limit that grants it. For the goal's
    budget: `for` "goal", `goal_id`, `needs_usd` and what the goal leaves each running task (`share_usd`); the
    goal's own budget resume works out the amount. A hold before a task's parallel first runs gives what the whole
    goal has left (`goal_left_usd`) in place of a share. That holds for a parallel hold written before it had its
    own sentence too: the amount it gave as each running task's share was what the whole goal had left.
    """
    held = _HOLD.match((reason or "").strip())
    if not held:
        return None
    what, need, why = held["what"], _amount(held[2]), held["why"]
    request: dict[str, Any] = {"what": what, "needs_usd": str(need)}
    if task := _TASK_WHY.match(why):
        left, limit = _amount(task[1]), _amount(task[2])
        add = max((need - left).to_integral_value(rounding=ROUND_CEILING), LEAST_ADD_USD)
        return request | {
            "for": "task",
            "left_usd": str(left),
            "limit_usd": str(limit),
            "add_usd": str(add),
            "to_usd": str(limit + add),
        }
    if goal := _GOAL_LEFT_WHY.match(why):
        return request | {"for": "goal", "goal_id": goal["goal"], "goal_left_usd": str(_amount(goal[2]))}
    if goal := _GOAL_WHY.match(why):
        if held["parallel"]:
            return request | {"for": "goal", "goal_id": goal["goal"], "goal_left_usd": str(_amount(goal[4]))}
        return request | {
            "for": "goal",
            "goal_id": goal["goal"],
            "share_usd": str(_amount(goal[4])),
            "running": int(goal["running"]),
        }
    return None
