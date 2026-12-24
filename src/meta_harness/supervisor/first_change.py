"""One decision, shared by the supervisor and the planner: whether Muxxy finds or files the change a stopped task needs
first.

A task whose record says its work needs another change first (failures.Read.unmerged) waits for that change. When no
open issue makes it, the wait would end only once a person asked for the change. So the planner looks for one, once
(planner/first_changes.py), and the Task Manager says that it does (rules._waits_for_work). Both read it here, so the
Task Manager never waits on the planner for an issue the planner leaves alone, as for a split (too_large.py)."""

from typing import Any

from meta_harness.config.kinds import remedy_tries
from meta_harness.planner import filings, goal_types
from meta_harness.run_service import routing
from meta_harness.said import capped
from meta_harness.supervisor import failures, ledger
from meta_harness.tasks import kinds

REMEDY = "first_change"
# How the key of each issue filed as such a change starts (filings.once): the goal, the issue it is for and the change.
FILED_AS = "first:"


def change_of(task: dict[str, Any]) -> str:
    """The change the stopped task's work needs first, in the words of the run or the review that said so."""
    return str((task.get("reason_facts") or {}).get("change") or "").strip()


def because(task: dict[str, Any]) -> str:
    """Why the change is looked for, which names it: the ledger knows one stop from another by this."""
    return capped(f"its task needs another change merged first: {change_of(task)}")


def due(goal: dict[str, Any] | None, task: dict[str, Any]) -> bool:
    """Whether the planner finds or files the change this stopped task needs first: its goal runs and acts without
    asking, the task is an issue's and named the change, this stop has waited on no issue (tasks/store.py
    set_waits_on), no earlier try found it for this stop, and the task policy's `remedies.first_change` tries for the
    issue are not used up.

    Two kinds of task are a person's to answer. A pull request Muxxy did not open belongs to its author, so what it
    needs first is theirs to say. And an issue filed here as another task's first change asks for no first change of
    its own: one stop files one issue, never a chain of them."""
    ref = str(task.get("external_ref") or "")
    if goal is None or goal.get("status") != "active" or goal.get("autonomy") == "ask" or not ref:
        return False
    if not failures.of(task).unmerged or not change_of(task) or goal_types.adopts(goal) or kinds.adopted(task):
        return False
    if task.get("waits_on") is not None:
        return False
    if ledger.tries_for_issue(ref, REMEDY) >= remedy_tries(routing.task_policy(), REMEDY):
        return False
    # The filings are read last: once the planner has looked, nothing asks for them.
    return not ledger.finding(task["id"], REMEDY, because(task)) and not filings.filed_as(ref, FILED_AS)
