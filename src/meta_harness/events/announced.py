"""The stored fields other parts of Muxxy act on, and the event that announces a change to each.

Pages do not read these fields on a pace of their own: an event tells them to look again. So a write that changes
one and records no event leaves a page showing what is no longer true until the next event of its kind, and a pass
finds the change only at its next timer's turn. `FIELDS` says, for each field, which events announce it and which
functions may write it; `tests/events/test_announced.py` fails any other function that writes one.
"""

from typing import NamedTuple

from meta_harness.health import scheduled

LINK, GOAL, TASK = "planner.issue_link", "planner.goal", "tasks.task"
STOP = "tasks.stop"


class Field(NamedTuple):
    """One announced field. events: the types that announce a change to it. writers: each function that may write it,
    as file:function under src/meta_harness. A function that makes the row is one too: the row's own event says it.
    what: what such an event says of this field, when one type announces several. An event of the same row that says
    something else announces nothing of it."""

    table: str
    column: str
    events: tuple[str, ...]
    writers: tuple[str, ...]
    what: tuple[str, ...] = ()


# Which goal has an issue, whether it is still in that goal, and whether it is open.
_PLACE = ("issue_closed", "issue_dropped", "issue_added", "issue_joined", "issue_reopened")
_HOLD = ("issue_released", "issue_held")
# What is noted on a stop after it was written. The stop itself, and what answers it, are written with the task's
# status, which task_status_changed tells.
NOTED = ("task_stop_changed",)

FIELDS = (
    Field(
        LINK,
        "state",
        _PLACE,
        (
            "planner/store.py:_add_ref",
            "planner/store.py:_plan_row",
            "planner/store.py:bind_task",
            "planner/store.py:close_link",
            "planner/store.py:reopen_link",
            "planner/store.py:save_link",
            "planner/store.py:save_sizing",
            "planner/store.py:set_link_state",
        ),
    ),
    Field(
        LINK,
        "dropped",
        _PLACE,
        (
            "planner/store.py:_add_ref",
            "planner/store.py:hold_for_repo",
            "planner/store.py:mark_removed",
            "planner/store.py:move_link",
            "planner/store.py:plan_for_person",
            "planner/store.py:plan_keep",
            "planner/store.py:plan_leave_out",
            "planner/store.py:plan_split",
            "planner/store.py:update",
        ),
    ),
    Field(
        LINK,
        "goal_id",
        _PLACE,
        (
            "planner/store.py:_add_ref",
            "planner/store.py:_plan_row",
            "planner/store.py:bind_task",
            "planner/store.py:save_link",
            "planner/store.py:save_sizing",
        ),
    ),
    Field(
        LINK,
        "held_kind",
        _HOLD,
        (
            "planner/issue_repo.py:lift_person_hold",
            "planner/plan_holds.py:_lift",
            "planner/plan_holds.py:hold",
            "planner/plan_holds.py:restore",
            "planner/plan_issue_again.py:free",
            "planner/plan_issue_again.py:put_back",
            "planner/store.py:_add_ref",
            "planner/store.py:claim_rest",
            "planner/store.py:hold_for_repo",
            "planner/store.py:place_link",
            "planner/store.py:plan_for_person",
            "planner/store.py:plan_keep",
            "planner/store.py:plan_split",
            "planner/store.py:ran_for_person",
            "planner/store.py:record_split",
            "planner/store.py:release_for_task",
            "planner/store.py:reopen_link",
            "planner/store.py:run_anyway",
            "planner/store.py:set_link_held",
            "planner/undo_split.py:_record",
        ),
    ),
    Field(
        LINK,
        "held_cause",
        _HOLD,
        ("planner/plan_holds.py:_lift", "planner/plan_holds.py:hold", "planner/plan_holds.py:restore"),
    ),
    Field(GOAL, "status", ("goal_changed", "goal_met"), ("planner/store.py:create", "planner/store.py:update")),
    Field(
        TASK,
        "status",
        ("task_status_changed",),
        (
            "tasks/store.py:_remake",
            "tasks/store.py:create",
            "tasks/store.py:drive",
            "tasks/store.py:recover",
            "tasks/store.py:requeue",
            "tasks/store.py:set_status",
        ),
    ),
    Field(STOP, "pressed_step", NOTED, ("stop_steps/stops.py:press",), ("pressed",)),
    Field(
        STOP,
        "splitting_at",
        NOTED,
        ("stop_steps/stops.py:end_split", "stop_steps/stops.py:start_split"),
        ("splitting", "split_ended"),
    ),
    Field(STOP, "fixed_at", NOTED, ("stop_steps/stops.py:fix",), ("fixed",)),
)

# A check of System health that no pass runs. It is declared so the planner can retire it (service.py `take_over`), and
# System health counts no missed run.
CHECK = scheduled.Check("planner", "announced changes", 60.0, 120.0)
