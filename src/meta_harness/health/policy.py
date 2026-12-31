"""System Health decisions. Only the human-action rule is live during the evidence trial."""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, Literal

from meta_harness import errors, outside
from meta_harness.health import deploys, latency, rules

# A card alone needs attention on Health. Needs you groups internal failures by system
# and high defects by filing mode. Setup has its own settings actions.
Action = Literal["card", "file", "send", "high"] | outside.System


def applying(problem: dict[str, Any]) -> bool:
    """Whether the last sweep still considers this problem current."""
    return problem.get("applies") is not False


def has_issue(problem: dict[str, Any]) -> bool:
    """A current open issue or a fix underway covers a duplicate filing, never a repair decision."""
    issue = problem.get("issue") or {}
    return (
        applying(problem)
        and problem.get("kind") == rules.DEFECT
        and problem.get("state") in (rules.FILED, rules.FIXING, rules.FIX_MERGED)
        and bool(issue.get("ref"))
        and not issue.get("missing")
        and not issue.get("closed_as")
    )


def action(problem: dict[str, Any], filing: str) -> Action | None:
    """Return the human action, if any. An optional filing button is not a request."""
    state, kind = problem.get("state"), problem.get("kind")
    if not applying(problem) or state == rules.DISMISSED:
        return None
    failed = bool(problem.get("filing_error") or problem.get("fix_error"))
    if kind == rules.DEPLOY:
        return "card" if failed else None

    buttons = problem.get("buttons") or ()
    if "send" in buttons and filing != "off":
        return "send"
    system = outside.classify(str(problem.get("message") or ""))
    ours = system is not None and system.ours
    if ours and (problem.get("counts") or {}).get("day"):
        return system
    if state in (rules.FIXING, rules.FIX_MERGED, rules.VERIFIED):
        return "card" if failed else None
    verdict = (problem.get("check") or {}).get("verdict")
    high = problem.get("priority") == rules.HIGH
    if kind != rules.DEFECT or verdict == rules.NOT_A_BUG:
        return "card" if failed or ours or kind == rules.SETUP else None
    # Reopening a closed issue or replacing a missing one is a repair decision, even at normal priority.
    if "file_issue" in buttons and filing != "off":
        # Ending a dismissal can put a problem back in suggested with its previous issue still attached.
        issue = problem.get("issue") or {}
        repair = state == rules.FILED or issue.get("closed_as") or issue.get("missing")
        if verdict == rules.UNSURE and (repair or failed or (high and problem.get("pattern"))):
            return "file"
        if state == rules.FILED:
            return "card"
        if high and (filing == "ask" or problem.get("filing_error")):
            return "file"
    # A busy queue or an inconclusive check leaves the next step with the automatic pass.
    if filing == "automatic" and state == rules.SUGGESTED and not problem.get("pattern"):
        return "card" if failed or ours else None
    if not high:
        return "card" if failed or ours else None
    if filing == "off" and state in (rules.SEEN, rules.SUGGESTED):
        return "high"
    if failed or ours or state in (rules.SUGGESTED, rules.REGRESSED) or problem.get("refiled"):
        return "card"
    return "card" if state == rules.FILED and not problem.get("goal_id") else None


def watching(problem: dict[str, Any]) -> bool:
    """Whether a high suggestion is waiting for evidence before the next automatic check."""
    return (
        problem.get("attention") is False
        and problem.get("state") == rules.SUGGESTED
        and problem.get("priority") == rules.HIGH
        and "file_issue" in problem["buttons"]
        and (problem.get("check") or {}).get("verdict") == rules.UNSURE
    )


@dataclass(frozen=True)
class LatencyPolicy:
    """Versioned trial defaults. The same tests apply to a deployed fix and a new problem."""

    version: int = 1
    slow_after: timedelta = timedelta(milliseconds=500)
    half_life: timedelta = timedelta(hours=2)
    window: timedelta = timedelta(hours=6)
    recent: timedelta = timedelta(hours=1)
    burst: timedelta = timedelta(minutes=15)
    sustained: timedelta = timedelta(minutes=5)
    minimum: int = 5
    high_minimum: int = 10
    active_share: float = 0.10
    high_share: float = 0.25
    burst_share: float = 0.50
    recovery_reads: int = 10
    quiet: timedelta = rules.DAY
    repeat_days: int = 3


@dataclass(frozen=True)
class RouteEvidence:
    """One normalized route and measurement version, after matching records and excluding deploys.

    Coverage runs from since through the end of the last complete minute. An empty tuple with
    coverage means idle. An overdue or missing source cannot supply a healthy minute.
    """

    minutes: tuple[latency.Minute, ...]
    since: datetime
    end: datetime
    valid_until: datetime
    settled: bool
    available: bool | None
    fixed_at: datetime | None = None
    excluded: tuple[deploys.Window, ...] = ()


@dataclass(frozen=True)
class Decision:
    """One replay result. Retain the last covered assessment through a gap, never its permissions."""

    version: int
    status: Literal["watching", "active", "expired", "unknown"]
    reason: str
    end: datetime
    priority: str | None = None
    reset: datetime | None = None
    repeat: datetime | None = None
    sample: latency.Sample | None = None
    short: latency.Sample | None = None
    slow_priority: str | None = None
    last_known: "Decision | None" = None
    pending: datetime | None = None


def _sustained(sample: latency.Sample, policy: LatencyPolicy) -> bool:
    """Two adjacent buckets alone can mean two requests only seconds apart."""
    return (
        len(sample.intervals) >= 2
        and sample.first_slow is not None
        and sample.last_slow is not None
        and sample.last_slow - sample.first_slow >= policy.sustained
    )


def _burst(short: latency.Sample, policy: LatencyPolicy) -> bool:
    return (
        short.reads >= policy.high_minimum
        and short.slow >= policy.burst_share * short.reads
        and _sustained(short, policy)
    )


def _priority(sample: latency.Sample, end: datetime, policy: LatencyPolicy) -> str | None:
    if (
        sample.reads < policy.minimum
        or sample.last_slow is None
        or sample.last_slow <= end - policy.recent
        or sample.share is None
        or sample.share < policy.active_share
        or not _sustained(sample, policy)
    ):
        return None
    if sample.reads >= policy.high_minimum and sample.share >= policy.high_share and len(sample.intervals) >= 3:
        return rules.HIGH
    return rules.NORMAL


def _qualifies(evidence: RouteEvidence, policy: LatencyPolicy, anchor: datetime) -> bool | None:
    """Check the anchored days still in this week. A missing day cannot end an investigation."""
    oldest = evidence.end - 7 * rules.DAY
    qualifying = 0
    for day in range(7):
        end = anchor - day * rules.DAY
        start = max(end - rules.DAY, oldest)
        if end <= oldest or (evidence.fixed_at and start < evidence.fixed_at):
            break
        if start < evidence.since:
            return None
        sample = latency.measure(evidence.minutes, start, end, policy.half_life)
        if sample.slow and sample.slow * 2 >= sample.reads:
            qualifying += 1
        elif day == 0:
            return False
        if qualifying >= policy.repeat_days:
            return True
    return False


def _covered(evidence: RouteEvidence, duration: timedelta, policy: LatencyPolicy) -> latency.Sample | None:
    """Use complete minutes for expiry, extending the lookback across restarts but never across lost coverage."""
    start = deploys.covered_since(evidence.end, duration, evidence.excluded)
    first = start.replace(second=0, microsecond=0)
    if first < evidence.since:
        return None
    return latency.measure(evidence.minutes, first, evidence.end, policy.half_life)


def decide(
    evidence: RouteEvidence, previous: Decision | None, policy: LatencyPolicy, as_of: datetime
) -> Decision | None:
    """Replay one complete edge minute. No result for fast traffic alone. Only settled time can expire a route."""
    end = evidence.end
    if (
        evidence.since > end
        or end > as_of
        or (previous and previous.end > end)
        or (evidence.fixed_at and evidence.fixed_at > end)
    ):
        raise errors.Fault("The route measurements are out of order.")
    pending = previous.pending if previous else None
    if previous and previous.status == "unknown":
        previous = previous.last_known
    if as_of >= evidence.valid_until:
        return Decision(policy.version, "unknown", "coverage", end, last_known=previous, pending=pending)
    if (
        pending
        and evidence.since <= pending - policy.burst
        and pending < end
        and (evidence.fixed_at is None or evidence.fixed_at < pending)
    ):
        # Backfill can arrive with the next minute. Only the minute with the failure can promote.
        replay = decide(replace(evidence, end=pending, settled=False), previous, policy, as_of)
        if replay is not None and replay.status != "unknown":
            previous = replay
            pending = None
    if any(m.reads and bool(m.slow) != (m.slowest > policy.slow_after) for m in evidence.minutes):
        raise errors.Fault("The slow read counts do not match the time limit.")
    reset = previous.reset if previous else None
    if evidence.fixed_at is not None:
        reset = max(reset or evidence.fixed_at, evidence.fixed_at)
    sample = latency.measure(evidence.minutes, end - policy.window, end, policy.half_life, reset=reset)
    short = latency.measure(evidence.minutes, end - policy.burst, end, policy.half_life, reset=reset)
    fresh = (
        sample.last_slow is not None
        and sample.last_slow >= end - timedelta(minutes=1)
        and (previous is None or previous.end < end)
    )
    if previous is None and not fresh and pending is None:
        return None
    if previous and previous.status == "expired" and not fresh and pending is None:
        return previous
    prior_repeat = previous.repeat if previous else None
    repeat = end if fresh and _qualifies(evidence, policy, end) else None
    missing_history = False
    if prior_repeat and not repeat:
        held = _qualifies(evidence, policy, prior_repeat)
        missing_history = held is None
        if held is not False:
            repeat = prior_repeat
    burst = evidence.since <= end - policy.burst and _burst(short, policy)
    complete = evidence.since <= end - policy.window
    level = rules.HIGH if burst else _priority(sample, end, policy) if complete else None
    # Aging fast reads out of a window cannot open a problem or raise its priority.
    if not fresh:
        prior = previous.slow_priority if previous else None
        if prior is None or level == rules.HIGH:
            level = prior
    result = Decision(policy.version, "watching", "insufficient", end, reset=reset, sample=sample, short=short)
    if not level and (missing_history or (not complete and not repeat)):
        return replace(
            result, status="unknown", reason="coverage", last_known=previous, pending=end if fresh else pending
        )
    if repeat or level:
        return replace(
            result,
            status="active",
            reason="repeat" if repeat and not missing_history else "slow",
            priority=rules.HIGH if repeat and not missing_history else level,
            repeat=repeat,
            slow_priority=level,
        )
    if evidence.available is None:
        return replace(
            result, status="unknown", reason="availability", last_known=previous, pending=end if fresh else pending
        )
    if evidence.settled and evidence.available:
        clean = _covered(evidence, policy.window, policy)
        if clean and not clean.slow and not clean.failures and clean.reads >= policy.recovery_reads:
            return replace(result, status="expired", reason="recovered", reset=end)
        day = _covered(evidence, policy.quiet, policy)
        if day and not day.slow:
            reason = "quiet" if day.reads else "no_traffic"
            return replace(result, status="expired", reason=reason, reset=end)
    return result
