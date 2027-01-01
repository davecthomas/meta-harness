"""What tells System health that its evidence changed (docs/technical-design.md, "System health").

Each feed stores evidence in the planner's tables, and the decisions read it there. A feed that stored something new
records one event once it is stored, so a decision never runs before the evidence it is about. A feed that found what
it already had records nothing.
"""

from typing import Any

CHANGED = "health_evidence_changed"
# The feeds, by the name their event gives.
REPORTS = "problem reports"
PROBLEMS = "problem log"
DEPLOYS = "deploys"
RELEASES = "releases"
IMPACT = "task impact"
SETTINGS = "settings and permissions"
TRAFFIC = "traffic"
CHECKS = "scheduled checks"


def changed(events: Any, feed: str) -> None:
    """Record that what a feed stored changed. Call it once the change is committed."""
    events.emit(CHANGED, {"feed": feed})


def of_releases(event: dict[str, Any]) -> bool:
    """Whether the event may mean a release with a deployed fix to check for: a deploy ended, or a fix was deployed."""
    return (event.get("payload") or {}).get("feed") in (DEPLOYS, PROBLEMS)
