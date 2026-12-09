"""Each event type declares what it changes of what a page shows, and the console reloads on exactly the types
that change something (VL-15044, docs/technical-design.md, "What Muxxy says")."""

import re
from pathlib import Path

from meta_harness.events.types import CHANGED, CHANGES, REGISTRY

GOAL_SYNC = Path(__file__).resolve().parents[2] / "console/src/features/goals/goalSync.ts"


def test_every_event_type_declares_what_it_changes():
    names = {event.name for event in REGISTRY}
    assert names - set(CHANGES) == set(), "an event type with no declaration: say what it changes, or ()"
    assert set(CHANGES) - names == set(), "a declaration for no event type"
    for name, changes in CHANGES.items():
        assert set(changes) <= set(CHANGED), name


def test_a_standing_or_a_retry_changes_the_task_and_the_needs():
    for name in ("task_standing", "task_retried", "task_driven", "task_recovered", "remedy_applied"):
        assert {"task", "needs"} <= set(CHANGES[name]), name


def test_the_consoles_work_events_are_the_types_that_change_something():
    source = GOAL_SYNC.read_text()
    listed = source[source.index("export const WORK_EVENTS = [") : source.index("];", source.index("WORK_EVENTS"))]
    assert set(re.findall(r'"([a-z_]+)"', listed)) == {name for name, changes in CHANGES.items() if changes}
