# Created by the meta-harness in run t-7baf753d8502:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Which reads of the edge run over their time, said once an hour for each path.

A read that is slow once is noise; a path that is often slow is a problem System health should list. The edge
times each read and keeps the count here, so one warning a path an hour says how many ran over and the slowest.

The count lives in the edge's memory and needs no store. A restart warns again at a path's next slow read, and
problems.py holds that warning like any other repeat within the hour, so a deploy adds no sighting to System health.
"""

import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass

log = logging.getLogger("meta_harness.edge")

# The least time between two warnings about one path.
WARN_EVERY_SECONDS = 3600.0
# A path segment that is an id: it has a digit in it, as a goal's, a task's or a number does. `v1` is not one.
_ID = re.compile(r"(?!v\d+$)[^/]*\d[^/]*")


def without_ids(path: str) -> str:
    """The path with each id taken out, so `/v1/goals/g-12/plan` and `/v1/goals/g-13/plan` are one path."""
    return "/".join("{id}" if _ID.fullmatch(part) else part for part in path.split("/"))


@dataclass
class _Path:
    """What one path has done since its last warning."""

    last_warned: float | None = None
    over: int = 0
    slowest: float = 0.0


class SlowReads:
    """Counts the reads that ran over `limit` seconds and warns about a path at most once an hour."""

    def __init__(self, limit: float, clock: Callable[[], float] = time.monotonic) -> None:
        self.limit = limit
        self.clock = clock
        self.paths: dict[str, _Path] = {}

    def saw(self, path: str, seconds: float) -> None:
        """Record a read of `path` that took `seconds`, and warn when it ran over and the hour is up."""
        if seconds <= self.limit:
            return
        key = without_ids(path)
        seen = self.paths.setdefault(key, _Path())
        seen.over += 1
        seen.slowest = max(seen.slowest, seconds)
        now = self.clock()
        if seen.last_warned is not None and now - seen.last_warned < WARN_EVERY_SECONDS:
            return
        log.warning(
            "Reads of %s ran over %.1fs: %d since the last warning, the slowest took %.2fs",
            key,
            self.limit,
            seen.over,
            seen.slowest,
            extra={"problem": "defect"},
        )
        seen.last_warned, seen.over, seen.slowest = now, 0, 0.0
