"""What follows a saved replacement of AI models: people's own picks move, and the people whose work ran on a replaced
model are told.

A sysadmin replaces a model in every job, tier and classifier with one save (config/api.py, the replace route), and
the configuration API then calls `after` in the same request:

- A person's own pick of a replaced model, for a kind of task, planning or reviews, becomes the new one
  (settings.move_picks), so nobody has to change their settings. Each person whose pick moved gets
  `user_settings_changed`, which names them as its `owner` and the sysadmin as who did it, so an open Settings page
  shows the new model.
- Each person with a goal underway that started a run on a replaced model gets one notice for the save, which names
  every replaced model their goals used (notices.MODELS_REPLACED). Its key names the saved version, so telling of a
  version twice adds no second notice. A run keeps the model it started on, and the next run takes the new one.

A run counts from its start: the run service records where each run came from before it starts (`run_provenance`),
with its goal and its candidate. So the person whose goal has its first run still going is told, and a run that has
ended is found the same way.
"""

from datetime import datetime
from typing import Any

from meta_harness import db, display, overrides, owners
from meta_harness.config import ai_models
from meta_harness.events import store as event_store
from meta_harness.planner import notices, settings, store
from meta_harness.work import Work

READS = Work.for_deployment("model replacement: the goals underway that ran on a replaced model")


def after(events: Any, swaps: dict[str, str], saved: dict[str, Any], who: str) -> None:
    """Moves people's picks of the replaced models and tells the people whose goals ran on one. swaps: each replaced
    <engine>:<model> with the one that took its place; saved: the version the replacement made; who: the sysadmin."""
    moved = settings.move_picks(swaps)
    if moved:
        overrides.forget()
    for person, picks in moved.items():
        changes = {f"overrides.{path}": change for path, change in picks.items()}
        events.emit("user_settings_changed", {"changes": changes, "owner": person}, actor=who)
    tell(events, swaps, int(saved["version"]))


def used_by(swaps: dict[str, str]) -> dict[str, set[str]]:
    """The replaced models each person's goals underway started a run on, by person. A goal underway is open and not
    paused (store.RUNNING_GOAL_STATUSES). Muxxy's own goals have no person to tell."""
    # The goal list holds the goals whoever is asking may read (store._seen), and a sysadmin's save reads their own.
    # Every person's goal counts here, so the read is the deployment's own work.
    with READS.run(), db.session(autocommit=True) as conn:
        owned = [(goal, owners.owner_of(goal)) for goal in store.list_goals(conn, list(store.RUNNING_GOAL_STATUSES))]
        theirs = {str(goal["id"]): person for goal, person in owned if person and not owners.is_system(person)}
        made = [datetime.fromisoformat(goal["created_at"]) for goal, _ in owned if str(goal["id"]) in theirs]
        # The events are asked only about these goals, and only from when the oldest of them was made.
        started = event_store.started_on(conn, list(theirs), min(made)) if theirs else []
    found: dict[str, set[str]] = {}
    for goal, candidate in started:
        model = ai_models.split(candidate)[1]
        if model in swaps:
            found.setdefault(theirs[goal], set()).add(model)
    return found


def tell(events: Any, swaps: dict[str, str], version: int) -> list[str]:
    """Gives each person with a goal underway that started a run on a replaced model one notice for this saved version,
    and returns who was told now. The notice names the replaced models their goals used, in the order replaced."""
    told = []
    for person, models in sorted(used_by(swaps).items()):
        named = [(display.model_name(old), display.model_name(new)) for old, new in swaps.items() if old in models]
        facts = {"swaps": [list(pair) for pair in dict.fromkeys(named)]}
        if notices.add(events, person, f"{notices.MODELS_REPLACED}:{version}", notices.MODELS_REPLACED, "", facts):
            told.append(person)
    return told
