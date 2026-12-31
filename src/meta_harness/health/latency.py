"""Latency evidence for one route. The caller supplies settled minutes outside deploy windows."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from math import exp2

_MINUTE = timedelta(minutes=1)


def _utc(at: datetime) -> datetime:
    if not isinstance(at, datetime) or at.utcoffset() is None:
        raise ValueError("Each time needs a time zone.")
    return at.astimezone(UTC)


def _boundary(at: datetime) -> datetime:
    at = _utc(at)
    if at.second or at.microsecond:
        raise ValueError("A minute must start on the minute.")
    return at


@dataclass(frozen=True)
class Minute:
    """One route's eligible reads and separate availability failures. The caller may scope the route itself."""

    start: datetime
    reads: int
    slow: int = 0
    first_slow: datetime | None = None
    last_slow: datetime | None = None
    slowest: timedelta = timedelta()
    failures: int = 0
    version: int = 1
    last_failure: datetime | None = None
    key: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "start", _boundary(self.start))
        if type(self.version) is not int or self.version < 1:
            raise ValueError("The measurement version must be a positive integer.")
        if self.key is not None and (not isinstance(self.key, str) or not self.key.strip()):
            raise ValueError("The route key cannot be blank.")
        if any(type(n) is not int or n < 0 for n in (self.reads, self.slow, self.failures)) or self.slow > self.reads:
            raise ValueError("Counts must be nonnegative integers. Slow reads cannot exceed total reads.")
        if not isinstance(self.slowest, timedelta) or self.slowest < timedelta() or (self.slowest and not self.reads):
            raise ValueError("The slowest duration must belong to a read and cannot be negative.")
        for field in ("first_slow", "last_slow", "last_failure"):
            at = getattr(self, field)
            if at is not None:
                at = _utc(at)
                if not self.start <= at < self.start + _MINUTE:
                    raise ValueError("Each observation must fall within its minute.")
                object.__setattr__(self, field, at)
        if self.last_failure is not None and not self.failures:
            raise ValueError("A failure time needs a failure.")
        if not self.slow:
            if self.first_slow is not None or self.last_slow is not None:
                raise ValueError("A slow read time needs a slow read.")
            return
        if self.first_slow is None or self.last_slow is None or not self.slowest:
            raise ValueError("Slow reads need first and last times and the slowest duration.")
        if self.first_slow > self.last_slow or (self.slow == 1 and self.first_slow != self.last_slow):
            raise ValueError("The first and last times must agree with the slow read count.")


@dataclass(frozen=True)
class Sample:
    """Raw counts, weighted slow share and UTC times for one window."""

    reads: int
    slow: int
    share: float | None
    intervals: frozenset[datetime]
    first_slow: datetime | None
    last_slow: datetime | None
    failures: int
    last_failure: datetime | None = None


def measure(
    minutes: tuple[Minute, ...],
    start: datetime,
    end: datetime,
    half_life: timedelta,
    *,
    reset: datetime | None = None,
) -> Sample:
    """Measure completed minutes in [start, end). A reset clears earlier slow evidence, not traffic or failures."""
    start, end = _boundary(start), _boundary(end)
    since = _boundary(reset) if reset is not None else start
    if start > end:
        raise ValueError("The window cannot end before it starts.")
    if not isinstance(half_life, timedelta) or half_life <= timedelta():
        raise ValueError("The half-life must be positive.")
    if len({(m.version, m.key) for m in minutes}) > 1:
        raise ValueError("Use one measurement version and route per sample.")
    if len({m.start for m in minutes}) != len(minutes):
        raise ValueError("Use only one aggregate per minute.")

    window = tuple(m for m in minutes if start <= m.start < end)
    affected = tuple(m for m in window if m.slow and m.start >= since)
    # The common decay since the newest read cancels in the ratio. Removing it keeps sparse samples measurable.
    newest = max((m.start for m in window if m.reads), default=end)
    # Binary weights have power-of-two denominators. Use one integer scale for both sums so
    # an exact share (such as one in ten in every minute) rounds only once, at division.
    ratios = {m.start: exp2((m.start - newest) / half_life).as_integer_ratio() for m in window if m.reads}
    scale = max((denominator for _, denominator in ratios.values()), default=1)
    weights = {at: numerator * (scale // denominator) for at, (numerator, denominator) in ratios.items()}
    total = sum(weights[m.start] * m.reads for m in window if m.reads)
    slow = sum(weights[m.start] * m.slow for m in affected)
    return Sample(
        reads=sum(m.reads for m in window),
        slow=sum(m.slow for m in affected),
        share=slow / total if total else None,
        intervals=frozenset(m.start.replace(minute=m.start.minute // 5 * 5) for m in affected),
        first_slow=min((m.first_slow for m in affected if m.first_slow is not None), default=None),
        last_slow=max((m.last_slow for m in affected if m.last_slow is not None), default=None),
        failures=sum(m.failures for m in window),
        last_failure=max((m.last_failure or m.start + _MINUTE for m in window if m.failures), default=None),
    )
