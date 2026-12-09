"""Each event type declares what it changes of what a page shows, and the console knows the same kinds of change
(docs/technical-design.md, "What Muxxy says")."""

import re
from pathlib import Path

from meta_harness.events.types import CHANGED, CHANGES, REGISTRY

CLIENT = Path(__file__).resolve().parents[2] / "console/src/client.ts"


def test_every_event_type_declares_what_it_changes():
    names = {event.name for event in REGISTRY}
    assert names - set(CHANGES) == set(), "an event type with no declaration: say what it changes, or ()"
    assert set(CHANGES) - names == set(), "a declaration for no event type"
    for name, changes in CHANGES.items():
        assert set(changes) <= set(CHANGED), name


def test_a_standing_or_a_retry_changes_the_task_and_the_needs():
    for name in ("task_standing", "task_retried", "task_driven", "task_recovered", "remedy_applied"):
        assert {"task", "needs"} <= set(CHANGES[name]), name


def test_the_console_knows_every_kind_of_change():
    source = CLIENT.read_text()
    listed = source[source.index("export const KINDS = [") : source.index("] as const;", source.index("KINDS"))]
    assert re.findall(r'"([a-z_]+)"', listed) == list(CHANGED)
