"""The Task Manager never starts over a task on a pull request Muxxy did not open (tasks/kinds.py PULL_REQUEST): a
start over closes the pull request and deletes its branch. It never picks the move, and the task's page never offers
it."""

from datetime import UTC, datetime

from meta_harness.supervisor import loop, moves, pulls
from meta_harness.tasks import kinds

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)


def _standing() -> dict:
    """A record that hands a task with an unresolved review to a person, Start over among its moves."""
    return {
        "owner": "operator",
        "situation": "review_unresolved",
        "reason": "its fixes did not settle the review",
        "moves": ["start_over", "fix_again", "merge_as_is"],
        "over": False,
        "system": "",
        "checked_at": NOW.isoformat(),
    }


def test_no_start_over_is_picked_or_offered_for_a_pull_request_muxxy_did_not_open():
    adopted = {"id": "t-1", "status": "review_unresolved", "kind": kinds.PULL_REQUEST, "pr_url": "https://x/pull/1"}
    ordinary = {**adopted, "kind": ""}

    assert loop._start_over_left(adopted) is False
    offered = (moves.served(_standing(), adopted) or {}).get("moves") or []
    assert "start_over" not in offered and "fix_again" in offered
    assert "start_over" in ((moves.served(_standing(), ordinary) or {}).get("moves") or [])
    assert not pulls.closes(adopted) and pulls.closes(ordinary), "no path closes its pull request"
