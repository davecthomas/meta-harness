# Created by the meta-harness in run t-68bd6e7e663a:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""When a goal last had activity: the latest of its own update and the last status change of any current open task.

The left pane lists open goals by this time, so a goal whose tasks keep moving stays on top."""

from datetime import datetime


def _at(value: object) -> datetime | None:
    """A stored time as a datetime, or nothing when it is missing or unreadable."""
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return None
    return None


def of(goal: dict, tasks: list[dict]) -> object:
    """The goal's `active_at`, in the form its `updated_at` has. A goal with no tasks takes its `updated_at`."""
    best, shown = _at(goal.get("updated_at")), goal.get("updated_at")
    for task in tasks:
        when = _at(task.get("status_changed_at"))
        if when is None:
            continue
        try:
            later = best is None or when > best
        except TypeError:  # a time with a zone against one without: keep the goal's own
            later = False
        if later:
            best, shown = when, task.get("status_changed_at")
    return shown
