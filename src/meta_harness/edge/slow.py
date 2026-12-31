# Created by the meta-harness in run t-7baf753d8502:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Which reads of the edge run over their time, said once an hour for each page.

A read that is slow once is noise; a page that is often slow is a problem System health should list. The edge
times each read and keeps the count here, so one warning a page an hour says how many ran over and the slowest.

The count lives in the edge's memory and needs no store. A restart warns again at a page's next slow read, and
problems.py holds that warning like any other repeat within the hour, so a deploy adds no sighting to System health.

Each page warns under a logger of its own (`page_log`), as each pass does (passes.py). A problem's signature reads its
logger, never the values its message names (problems.signature), so System health holds each page's slow reads as a
problem of its own. Under one logger every page was one problem: a fix that made one page fast was judged by the
others' warnings, and the problem came back each time.

A slowdown that touches many pages a few times a day, such as a slow database, would then reach no page's lines on
its own. So when reads of several pages ran over within the hour, one more warning says so, under a logger of its
own (`MANY`), at most once an hour: a problem apart from each page's.

The edge's middleware times a read until its answer starts. A stream, such as the console's event stream, counts
only for the time it took to open, so it is timed like any other read, as a page of its own.
"""

import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass

# The loggers the warnings go under: this one, then the page.
PAGES = "meta_harness.edge.slow_reads"
# The logger of the warning that many pages ran over within the hour.
MANY = "meta_harness.edge.slow_pages"

# The least time between two warnings about one page, and between two warnings that many pages ran over.
WARN_EVERY_SECONDS = 3600.0
# How many pages must have run over within the hour for the warning that many did.
MANY_PAGES = 3
# How many of the slowest pages that warning names.
NAMED_PAGES = 3
# The most pages the edge keeps a count for. A path is text a caller sends, so past this many, a new one counts as
# OTHER: no caller grows the edge's memory or System health's list without end.
MOST_PAGES = 200
OTHER = "/v1/{other}"
# A path segment that is an id: it has a digit in it, as a goal's, a task's or a number does. `v1` is not one.
_ID = re.compile(r"(?!v\d+$)[^/]*\d[^/]*")


def hourly(logger: str) -> bool:
    """Recognize slow-read summaries, including the old logger shared by all pages."""
    return logger in (MANY, PAGES) or logger.startswith(PAGES + ".")


def page_log(key: str) -> logging.Logger:
    """The logger a page's warning goes under: one for each page (`page_of`), so each is a System health problem of
    its own."""
    return logging.getLogger(f"{PAGES}.{key.lstrip('/')}")


def page_of(path: str) -> str:
    """The page a path reads: the path with each id taken out, so `/v1/goals/g-12/plan` and `/v1/goals/g-13/plan`
    are one page, and with a repo's owner and name taken out, so each repo's checks are one page."""
    parts = ["{id}" if _ID.fullmatch(part) else part for part in path.split("/")]
    if parts[1:3] == ["v1", "repos"] and len(parts) >= 5:
        parts[3:5] = ["{owner}", "{name}"]
    return "/".join(parts)


@dataclass
class _Page:
    """What one page has done since its last warning, and when a read of it last ran over."""

    last_warned: float | None = None
    over: int = 0
    slowest: float = 0.0
    last_over: float | None = None
    # The slowest read that ran over since the last warning that many pages did, or since an hour with none.
    slowest_lately: float = 0.0


class SlowReads:
    """Counts the reads that ran over `limit` seconds and warns about a page at most once an hour, and about many
    pages at most once an hour."""

    def __init__(self, limit: float, clock: Callable[[], float] = time.monotonic) -> None:
        self.limit = limit
        self.clock = clock
        self.pages: dict[str, _Page] = {}
        self.many_warned: float | None = None

    def saw(self, path: str, seconds: float, status: int = 200) -> None:
        """Record a read of `path` that took `seconds` and answered with `status`, and warn when it ran over and the
        hour is up. A refused or failed read (400 and above) counts for no page: its path may be any text a caller
        sends."""
        if seconds <= self.limit or status >= 400:
            return
        key = page_of(path)
        if key not in self.pages and len(self.pages) >= MOST_PAGES:
            key = OTHER
        page = self.pages.setdefault(key, _Page())
        now = self.clock()
        if page.last_over is None or now - page.last_over >= WARN_EVERY_SECONDS:
            page.slowest_lately = 0.0
        page.over += 1
        page.slowest = max(page.slowest, seconds)
        page.last_over = now
        page.slowest_lately = max(page.slowest_lately, seconds)
        if page.last_warned is None or now - page.last_warned >= WARN_EVERY_SECONDS:
            self._warn_page(key, page, now)
        self._warn_many(now)

    def _warn_page(self, key: str, page: _Page, now: float) -> None:
        """Says how many reads of the page ran over since its last warning, and the slowest."""
        log = page_log(key)
        log.warning(
            "Reads of %s ran over %.1fs: %d since the last warning, the slowest took %.2fs",
            key,
            self.limit,
            page.over,
            page.slowest,
            extra={"problem": "defect"},
        )
        page.last_warned, page.over, page.slowest = now, 0, 0.0

    def _warn_many(self, now: float) -> None:
        """Says how many pages had a read run over within the hour, and the slowest of them, once MANY_PAGES did."""
        if self.many_warned is not None and now - self.many_warned < WARN_EVERY_SECONDS:
            return
        hour = [
            (key, page)
            for key, page in self.pages.items()
            if page.last_over is not None and now - page.last_over < WARN_EVERY_SECONDS
        ]
        if len(hour) < MANY_PAGES:
            return
        slowest = sorted(hour, key=lambda item: item[1].slowest_lately, reverse=True)[:NAMED_PAGES]
        log = logging.getLogger(MANY)
        log.warning(
            "Reads of %d pages ran over %.1fs in the last hour. The slowest: %s",
            len(hour),
            self.limit,
            ", ".join(f"{key} {page.slowest_lately:.2f}s" for key, page in slowest),
            extra={"problem": "defect"},
        )
        self.many_warned = now
        for _key, page in hour:
            page.slowest_lately = 0.0
