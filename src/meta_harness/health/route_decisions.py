"""Compare the same route at the latest measured minute and the latest reconciled minute."""

from dataclasses import replace
from datetime import datetime

from meta_harness.health import policy
from meta_harness.health.decisions import MINUTE, Record


def _advance(
    evidence: policy.RouteEvidence, previous: policy.Decision | None, limits: policy.LatencyPolicy, now: datetime
) -> policy.Decision | None:
    """Replay missed failure minutes before the latest one. Quiet minutes cannot open or promote a route."""
    if previous and previous.end > evidence.end:
        return policy.Decision(
            limits.version,
            "unknown",
            "coverage",
            previous.end,
            last_known=previous.last_known if previous.status == "unknown" else previous,
        )
    original = previous
    if now < evidence.valid_until:
        if previous and previous.status == "unknown" and previous.pending is None:
            # An unknown boundary never counted the minutes that arrived while the feed was missing.
            previous = previous.last_known
        ends = sorted(
            minute.start + MINUTE
            for minute in evidence.minutes
            if minute.slow
            and evidence.since <= minute.start
            and minute.start + MINUTE < evidence.end
            and (previous is None or previous.end <= minute.start)
            and (not evidence.fixed_at or evidence.fixed_at <= minute.start)
        )
        for end in ends:
            previous = policy.decide(replace(evidence, end=end, settled=False), previous, limits, now)
    # A gap with no last-known incident still needs to finish on a covered, healthy window.
    return policy.decide(evidence, previous or original, limits, now)


def evaluate(
    recent: policy.RouteEvidence,
    settled: policy.RouteEvidence,
    prior: Record | None,
    now: datetime,
    limits: policy.LatencyPolicy = policy.LatencyPolicy(),
    *,
    warning: datetime | None = None,
) -> tuple[policy.Decision | None, policy.Decision | None, bool]:
    """Provisional evidence can veto a recovery but never prove one. Both clocks must support a repair."""
    unmeasured = not prior or (
        prior.decision.status == "unknown" and not prior.settled and not prior.decision.last_known
    )
    if unmeasured and not any(m.slow for m in recent.minutes) and not any(m.slow for m in settled.minutes):
        if warning is None:
            if not prior:
                return None, None, False
        else:
            # A legacy warning supplies no denominator. Only later measured minutes can settle it.
            baseline = policy.Decision(limits.version, "unknown", "coverage", settled.end)
            if warning < settled.end:
                later = replace(settled, since=max(settled.since, warning))
                measured = _advance(later, baseline, limits, now)
                if measured and measured.status == "expired" and recent.available and now < recent.valid_until:
                    return measured, measured, False
            return baseline, None, False
    previous = prior.decision if prior else None
    baseline = prior.settled if prior else None
    if baseline is None and previous and previous.status == "unknown" and previous.last_known is None:
        # Nothing settled before the first gap. Never carry a provisional failure into the settled sample.
        baseline = policy.Decision(limits.version, "unknown", "coverage", settled.end)
    confirmed = _advance(settled, baseline, limits, now)
    if confirmed and confirmed.status == "expired":
        # A newer observation vetoes the earlier all-clear, even if it is still below the active threshold.
        newer = any(confirmed.end <= m.start < recent.end and (m.slow or m.failures) for m in recent.minutes)
        if not newer and recent.available and now < recent.valid_until:
            return confirmed, confirmed, False
        if previous is None or previous.end <= confirmed.end:
            previous = confirmed
    answer = _advance(recent, previous, limits, now)
    eligible = bool(
        answer
        and confirmed
        and answer.status == confirmed.status == "active"
        and answer.slow_priority == confirmed.slow_priority == "high"
        and answer.reset == confirmed.reset
        and recent.available
        and settled.available
    )
    return answer, confirmed, eligible
