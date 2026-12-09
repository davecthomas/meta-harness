"""Each event type declares what it changes of what a page shows (events/types.py CHANGES), and the event
service sends that with each event to a stream that asks for what changed (docs/technical-design.md, "What Muxxy
says")."""

import re
from pathlib import Path

from meta_harness.costs import model_source
from meta_harness.events.types import CHANGED, CHANGES, EVERYONES, OWN, REGISTRY, naming
from meta_harness.tasks import run_times, spend

GOAL_SYNC = Path(__file__).resolve().parents[2] / "console/src/features/goals/goalSync.ts"


def test_every_event_type_declares_what_it_changes():
    names = {event.name for event in REGISTRY}
    assert names - set(CHANGES) == set(), "an event type with no declaration: say what it changes, or ()"
    assert set(CHANGES) - names == set(), "a declaration for no event type"
    for name, changes in CHANGES.items():
        assert set(changes) <= set(CHANGED), name
        assert len(set(changes)) == len(changes), f"{name} names a kind twice"


def test_every_kind_is_named_by_some_event_type():
    for kind in CHANGED:
        assert naming(kind), f"no event type changes `{kind}`: a read on it would never be read again"
    assert set(EVERYONES) | set(OWN) <= set(CHANGED)


def test_a_standing_or_a_retry_changes_the_task_and_the_needs():
    for name in ("task_standing", "task_retried", "task_driven", "task_recovered", "remedy_applied"):
        assert {"task", "needs"} <= set(CHANGES[name]), name


def test_the_events_a_tasks_spend_is_added_from_change_the_spend():
    """A task's Spend, and its goal's, are added up from these events as they are read (tasks/spend.py), so each
    changes what the Spend routes answer."""
    assert set(spend.SPEND_EVENT_TYPES) == set(naming("spend"))


def test_the_events_a_tasks_run_times_are_read_from_change_the_task():
    """A task's row carries when its run started and ended, read from these events (tasks/run_times.py)."""
    for name in run_times.EVENT_TYPES:
        assert "task" in CHANGES[name], name


def test_a_runs_own_chatter_changes_nothing():
    """Several of these arrive each second while a task works. One that named a kind would read a page again at
    each: 781 reads in one minute, measured on production on 2026-12-09."""
    for name in ("turn_started", "turn_finished", "model_call", "model_text", "tool_call", "tool_result"):
        assert CHANGES[name] == (), name


def test_a_cost_counted_at_the_harvest_changes_no_page_by_itself():
    """The planner's own model calls are counted by the harvest (costs/model_source.py), not as they are
    recorded, so none changes a task's or a goal's spend."""
    counted_later = set(model_source.EVENT_TYPES.split(",")) - set(spend.SPEND_EVENT_TYPES)
    assert counted_later, "the harvest counts more than a task's own runs"
    for name in counted_later:
        assert "spend" not in CHANGES[name], name


def test_a_persons_own_events_and_everyones_name_no_goal():
    """These reach a console by who did them, or reach every console, so none is an event of one goal's work."""
    for name in naming(*OWN, *EVERYONES):
        assert not {"task", "issue", "goal", "plan"} & set(CHANGES[name]), name


def test_the_consoles_work_events_each_change_something():
    """The console's own list of types goes when it reads `changes` from the stream. Until then each type on it
    is one that changes something."""
    source = GOAL_SYNC.read_text()
    listed = source[source.index("export const WORK_EVENTS = [") : source.index("];", source.index("WORK_EVENTS"))]
    assert set(re.findall(r'"([a-z_]+)"', listed)) <= set(naming())
