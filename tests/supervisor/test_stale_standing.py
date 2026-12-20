"""A standing is a pass behind a task whose status changed after the Task Manager last looked: it offers no ranked
move and asks nothing until the next pass (VL-15044)."""

from meta_harness.planner import actions
from meta_harness.supervisor import moves
from meta_harness.supervisor.goals import COUNTS_AS


def _standing(**fields) -> dict:
    return {
        "owner": "operator",
        "situation": "failed",
        "moves": ["retry"],
        "checked_at": "2026-12-03T20:00:00+00:00",
        **fields,
    }


def test_a_retried_task_offers_no_old_retry_and_asks_nothing_until_the_next_pass():
    retried = {"status": "queued", "status_changed_at": "2026-12-03T20:05:00+00:00", "status_reason": "retried"}
    served = moves.served(_standing(), retried)
    assert "retry" not in served["moves"] and served["recommended"] is None
    assert "cancel" in served["moves"], "what a person may always do stays"
    assert not actions.waits_on_operator({**retried, "standing": _standing()})


def test_a_standing_as_new_as_its_task_offers_its_moves():
    failed = {"status": "failed", "status_changed_at": "2026-12-03T19:55:00+00:00", "status_reason": "x"}
    assert moves.served(_standing(), failed)["moves"] == ["retry", "cancel"]
    assert actions.waits_on_operator({**failed, "standing": _standing()})


def test_one_owner_table_decides_who_is_asked():
    assert actions.ASKED_OF == {owner: counts == "yours" for owner, counts in COUNTS_AS.items()}
