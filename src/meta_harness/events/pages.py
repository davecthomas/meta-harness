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
