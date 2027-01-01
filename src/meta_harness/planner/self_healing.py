"""The Self-healing system: the goal that watches System health's label and fixes each issue System health files.

    GET /v1/sysadmin/self-healing   what New goal's "Self-healing system" card sets, and the open goal that
                                    watches the label, for the card and the System health tab's Fixing row

The card is a preset of "Watch a label". It sends POST /v1/goals with `watch: {"preset": "self_healing"}`, the
budget per month and the level, and the route runs its checks for a watch on it: a monthly budget, and one open
goal per label in the same place. This module adds what differs. Only a sysadmin may send the preset. The server
sets the rest: the label (health.settings.LABEL), the tracker and project System health files in, Muxxy's own
repo as the watch's only repo, the title and the statement. The goal is owned by `system` and has the `sysadmin`
audience, as System health's own goals have (owners.py): only a sysadmin sees it, its tasks and its costs, and
the deployment's keys pay for it. The sysadmin who started it is its creator. It works on GitHub as the GitHub
App, as System health's goals do.

The card is the one way to start it: no other goal may take the label, by a new goal or a change to one. While
it watches, a save of System health's settings keeps their tracker and project (`tracker_kept`), so it watches
where System health files. A change to it sets only its budget per month and its level.
"""

from meta_harness import spoken
import asyncio
import logging
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import psycopg
from fastapi import Depends, FastAPI
from pydantic import BaseModel

from meta_harness import access_levels, auth, errors, owners, shown
from meta_harness.health import settings as health_settings
from meta_harness.planner import membership
from meta_harness.planner import cost_facts, goal_types, planning_spend, store, watch
from meta_harness.trackers import registry as tracker_registry

log = logging.getLogger("meta_harness.planner")

# The preset's name in a watch request (watch.WatchIn.preset).
PRESET = "self_healing"
TITLE = "Self-healing system"
# What a request for the preset may carry: the preset, the budget per month and the level. The statement is the
# preset's own, which the request may leave out (`with_statement`).
SENT = frozenset({"watch", "max_usd", "autonomy", "statement"})
# What a change to the goal may set: its budget per month and its level, which auto_merge follows.
CHANGES = frozenset({"max_usd", "autonomy", "auto_merge"})

ONLY_A_SYSADMIN = "Only a sysadmin can start the Self-healing system goal."
ONLY_THE_CARD = (
    "{label} is System health's label. Only the Self-healing system card on New goal starts a goal with it, and "
    "only a sysadmin sees that card."
)
CARD_SETS = "The Self-healing system card sets everything but the budget per month and the level. Leave out: {fields}."
RUNNING = (
    'The goal "{title}" ({goal_id}) already fixes the issues System health files. Open it to change its budget or '
    "level."
)
NO_PLACE = (
    "System health has no working issue tracker and project, so the goal has no place to watch. Set them under "
    "Configuration, System health."
)
OWN_TRACKER = (
    "System health files its issues in Muxxy's own tracker, which a goal can't watch. Pick another tracker under "
    "Configuration, System health."
)
GOAL_CHANGES = "The Self-healing system goal changes only its budget per month and its level. Leave out: {fields}."
KEPT = (
    "tracker and project can't change while the goal {title} watches System health's label. Stop watching on that "
    "goal first."
)


def preset(body: Any) -> bool:
    """Whether a new goal's request is the Self-healing system card's."""
    return body.watch is not None and body.watch.preset == PRESET


def with_statement(data: Any) -> Any:
    """A new goal's request with the preset's statement, when it is the preset's and leaves the statement out: the
    server sets it, so the card sends only the budget and the level. Any other request as it came."""
    if not isinstance(data, dict) or "statement" in data:
        return data
    asked = data.get("watch")
    if isinstance(asked, dict) and asked.get("preset") == PRESET:
        return {**data, "statement": watch.statement(health_settings.LABEL)}
    return data


def is_goal(goal: dict[str, Any]) -> bool:
    """Whether the goal is a Self-healing system goal: a sysadmin goal that watches System health's label. The rule
    is the goal type's (goal_types.is_self_healing)."""
    return goal_types.is_self_healing(goal)


def watching() -> dict[str, Any] | None:
    """The open Self-healing system goal whose watch is on, the oldest first; None when there is none."""
    return next((goal for goal in watch.watching_now() if is_goal(goal)), None)


def offered(labels: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The labels a goal's label field offers: every one but System health's, which only the card takes."""
    return [entry for entry in labels if not goal_types.is_health_label(entry.get("label"))]


def refuse_label(label: str | None) -> None:
    """Refuses a goal that would take System health's label any way but the card's."""
    if goal_types.is_health_label(label):
        raise errors.YoursToFix(ONLY_THE_CARD.format(label=health_settings.LABEL))


def fill(body: Any) -> list[str]:
    """Checks a request for the preset and sets what the card sets on it, in place. Returns the watch's repos:
    Muxxy's own, as the registry spells it.

    Raises:
        auth.NotAllowed: The person asking may not change the system goals (access_levels.SYSTEM_GOAL).
        errors.YoursToFix: The request sets more than the budget per month and the level.
        errors.NotNow: System health's settings name no place a goal can watch, or Muxxy's own repo is not known.
    """
    if not owners.changes_area(access_levels.SYSTEM_GOAL):
        raise auth.NotAllowed(ONLY_A_SYSADMIN)
    extra = sorted(body.model_fields_set - SENT)
    if body.watch.repos:
        extra.append("watch.repos")
    if body.statement != watch.statement(health_settings.LABEL):
        extra.append("statement")
    if extra:
        raise errors.YoursToFix(CARD_SETS.format(fields=", ".join(extra)))
    health = health_settings.current()
    if {"tracker", "project"} & {*health.unset, *health.wrong}:
        raise errors.NotNow(NO_PLACE)
    if health.tracker == tracker_registry.OWN.scheme:
        raise errors.NotNow(OWN_TRACKER)
    if health.repo_missing:
        raise errors.NotNow(health_settings.remedied(health.repo_missing))
    body.label = health_settings.LABEL
    body.title = TITLE
    body.tracker = health.tracker
    body.tracker_settings = health_settings.told(health)
    return [health.repo]


def refuse_second(conn: psycopg.Connection) -> None:
    """Refuses a second Self-healing system goal while one watches, naming the one that does. Run it in the
    transaction that saves the goal, before watch.refuse_taken: it takes the label's lock, as that does."""
    watch.lock(conn, health_settings.LABEL)
    if (found := watching()) is not None:
        raise errors.NotNow(RUNNING.format(title=found.get("title") or TITLE, goal_id=found["id"]))


def refuse_change(goal: dict[str, Any], sent: set[str], label: str | None) -> None:
    """Refuses a person's change that sets more than the budget per month and the level of a Self-healing system
    goal, or gives another goal System health's label. sent: the fields the change sets, and the other parts it
    sends (refs, drop, text). label: the label it sets, when it sets one."""
    if is_goal(goal):
        if extra := sorted(sent - CHANGES):
            raise errors.YoursToFix(GOAL_CHANGES.format(fields=", ".join(extra)))
        return
    if "label" in sent:
        refuse_label(label)


def tracker_kept(document: dict[str, Any]) -> list[str]:
    """Why a System health document may not be saved: it moves the tracker or project away from where the open
    Self-healing system goal watches. Empty when no such goal watches, or the document keeps the place."""
    found = watching()
    if found is None:
        return []
    project = str((found.get("tracker_settings") or {}).get("project") or "")
    if document.get("tracker") == found.get("tracker") and str(document.get("project") or "") == project:
        return []
    return [KEPT.format(title=found.get("title") or TITLE)]


class Fixing(BaseModel):
    """The open Self-healing system goal, as the Fixing row shows it."""

    id: str
    title: str
    status: str
    autonomy: str
    # Its issues with a task under way. None when the Task API could not say.
    in_progress: int | None
    # What it spent this month, and its budget per month.
    spent_usd: str | None
    max_usd: str | None


def _in_progress(tasks: Any, goal_id: str) -> int | None:
    """How many of the goal's issues have a task under way: its tasks that are not over, its planning runs and the
    reviews and fixes inside a task left out. None when the Task API could not say, which the row leaves out."""
    try:
        found = membership.current(cost_facts.every_task(tasks, goal_id, list(shown.NOT_OVER)))
    except Exception as err:  # noqa: BLE001 - the row shows the goal without the count
        log.warning("could not read the Self-healing system goal's tasks: %s", err, extra={"problem": "outside"})
        return None
    return sum(
        1 for t in found if t.get("task_type") not in planning_spend.PLANNING_TYPES and not t.get("parent_task_id")
    )


def _amount(value: Any) -> str | None:
    """An amount in dollars and cents, as the goal's row holds it; None for none."""
    return None if value is None else f"{Decimal(str(value)):.2f}"


def register(app: FastAPI, operator: Callable[..., str], tasks: Any) -> None:
    """Adds the read the card and the Fixing row share. Whoever reads the system goals reads it: a sysadmin and a
    Muxxy dev (the access table holds the route to access_levels.SYSTEM_GOAL)."""

    @app.get(
        "/v1/sysadmin/self-healing",
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "It fills the Self-healing system card on New goal and the Fixing row on the System health tab, whose goal the kind goal finds.",
                never=spoken.Never.FORM,
            )
        ),
    )
    async def self_healing(who: str = Depends(operator)) -> dict:
        """What the card sets: the label, the title, System health's tracker and project, and Muxxy's own repo
        ("" while the registry lacks it). goal: the open goal that watches the label, or null."""
        health = await asyncio.to_thread(health_settings.current)
        found = await asyncio.to_thread(watching)
        goal = None
        if found is not None:
            goal = Fixing(
                id=found["id"],
                title=found.get("title") or TITLE,
                status=found["status"],
                autonomy=store.autonomy_of(found),
                in_progress=await asyncio.to_thread(_in_progress, tasks, found["id"]),
                spent_usd=_amount(found.get("spent_usd")),
                max_usd=_amount(found.get("max_usd")),
            ).model_dump()
        return {
            "label": health_settings.LABEL,
            "title": TITLE,
            "tracker": health.tracker,
            "project": health.project,
            "repo": health.repo,
            "goal": goal,
        }
