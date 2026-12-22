"""The planner's pass that works out the size of VM the work needs (sizing.py) and keeps it, so what needs the
sysadmins can read it (docs/technical-design.md, Scale and cost). It changes nothing on the VM: a sysadmin moves it
with the Scale and cost page's Restart button (restart.py).
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from meta_harness import db
from meta_harness.costs import machine, sizing

log = logging.getLogger("meta_harness.costs")

# The pass, as passes.every names it.
NAME = "VM size plan"
EVERY_SECONDS = 300.0
EVENT = "vm_size_planned"
# Why Muxxy does not move to the size picked yet: "" when nothing holds the move, or when the VM runs that size.
# A smaller size that waits until every day the rule reads has a record.
DAYS = "days"


def turn(events: Any) -> sizing.Plan | None:
    """One turn of the pass: works out the plan, keeps it in place of the last, and sends `vm_size_planned` when the
    size picked or the slots needed changed. Returns the plan, None while no day of demand is recorded."""
    with db.session(autocommit=True) as conn:
        plan, runs, sizes = sizing.work_out(conn, datetime.now(UTC))
        before = sizing.kept(conn)
        sizing.keep(conn, plan)
    if plan is None or (before is not None and _decided(before) == _decided(plan)):
        return plan
    events.emit(EVENT, _payload(plan, runs, sizes), actor="planner")
    log.info("the size the work's demand calls for is %s, for %s slots", plan.machine_type, plan.slots_needed)
    return plan


def _decided(plan: sizing.Plan) -> tuple[str, str | None, int]:
    """What a plan decides: one that differs only in the days it read, or in when it was worked out, is no change."""
    return plan.machine_type, plan.later_machine_type, plan.slots_needed


def _payload(plan: sizing.Plan, runs: machine.Size | None, sizes: list[sizing.Priced]) -> dict[str, Any]:
    """The event of a plan. Its machine_type is the size the demand calls for, the smaller one while that waits."""
    picked = plan.later_machine_type or plan.machine_type
    return {
        "slots_needed": plan.slots_needed,
        "days": plan.days,
        "days_read": plan.days_read,
        "days_recorded": plan.days_recorded,
        "minutes": plan.minutes,
        "repeat_days": plan.repeat_days,
        "machine_type": picked,
        # None for the size the VM runs, when Machine prices does not list it and its record has no slots.
        "slots": next((size.slots for size in sizes if size.machine_type == picked), runs.slots if runs else None),
        "from_machine_type": runs.machine_type if runs else None,
        "from_slots": runs.slots if runs else None,
        "waits": DAYS if plan.later_machine_type else "",
    }
