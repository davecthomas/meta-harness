"""How each attempt of a task ended, from the events that record it.

The Task page's Attempts tab (`GET /v1/pulls/{task_id}/attempts`) and a conversation's answers about a task's runs
(planner/things_work.py) both read them here, so the two name the same attempts and say the same of each. The route adds
what each attempt changed, which takes a read of its workspace.
"""

from typing import Any

from meta_harness.events.client import Events
from meta_harness.supervisor import explain

# The most attempts one read answers with.
MOST = 500
# The decisions of a run that did not fail: it finished, or handed its work over at its turn checkpoint.
NOT_FAILED = ("finished", "step_up")


def recorded(events: Events, task_id: str) -> list[dict[str, Any]]:
    """Each attempt of the task that ended, oldest first: its number and run, its candidate, how and when it ended, and
    what it spent. `why` says what its failure was, in words, when a rule knows it (supervisor/explain.py). The events
    are read as whoever is asking, and one who may not see the goal's spend is given none (owners.spend_events)."""
    found = []
    for event in events.read(0, MOST, task_id=task_id, event_type="attempt_finished")["events"]:
        payload = event["payload"]
        decision, detail = payload.get("decision"), payload.get("detail")
        found.append(
            {
                "attempt": payload.get("attempt"),
                "run_id": event.get("run_id"),
                "candidate": payload.get("candidate"),
                "decision": decision,
                "detail": detail,
                "why": explain.named(detail) if detail and decision not in NOT_FAILED else None,
                "spent_usd": payload.get("spent_usd"),
                "ended_at": event.get("time_utc"),
            }
        )
    return found
