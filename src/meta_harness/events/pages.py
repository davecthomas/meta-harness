"""Reading every event that matches, for a figure that one page could leave part of out."""

from collections.abc import Callable
from typing import Any

# The most events one read of the event service answers with.
PAGE = 5000


def every(read: Callable[..., dict[str, Any]], **filters: str) -> list[dict[str, Any]]:
    """Every event the filters match, oldest first, page after page. read: the event client's read."""
    found: list[dict[str, Any]] = []
    after = 0
    while True:
        page = read(after, PAGE, **filters)["events"]
        found += page
        if len(page) < PAGE:
            return found
        after = page[-1]["position"]


# The most task ids one read names: keeps the events URL far below the 16 KB the event service accepts.
IDS_PER_READ = 200


def for_tasks(read: Callable[..., dict[str, Any]], task_ids: list[str], **filters: str) -> list[dict[str, Any]]:
    """Every event of these tasks the filters match, IDS_PER_READ tasks to a read, each read in full. A read for
    each task made a page that sums a goal's tasks wait on one read per task, and the scheduler's budget check
    read that way for every goal it admits. read: the event client's read."""
    found: list[dict[str, Any]] = []
    ids = list(dict.fromkeys(task_id for task_id in task_ids if task_id))
    for start in range(0, len(ids), IDS_PER_READ):
        found += every(read, task_id=",".join(ids[start : start + IDS_PER_READ]), **filters)
    return found
