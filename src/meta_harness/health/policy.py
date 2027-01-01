"""System Health decisions. Only the human-action rule is live during the evidence trial."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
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
class Occurrence:
    """A final failure. Only an operation ID proves independence. Units are confirmed, not log mentions."""

    at: datetime
    operation: str | None = None
    units: tuple[str, ...] = ()


# The `valid_until` of evidence, and of a decision, that stands until something changes. Every other one is a time the
# product names, such as when a check is due or a dismissal ends.
NO_DEADLINE = datetime(9000, 1, 1, tzinfo=UTC)


@dataclass(frozen=True)
class SignalEvidence:
    """One scoped signal and measurement version through the last complete interval.

    The owner supplies current blocks, unresolved loss and the check of this exact symptom.
    A pass covers all failures in this scope through the check time. A partial retry or
    provider status change is not a passing check for the whole scope. A scheduled source
    supplies its next deadline including the timeout, and the streak from actual runs.
    A source with delayed reports supplies quiet_through, the last time it can prove quiet.
    """

    kind: str
    end: datetime
    since: datetime
    valid_until: datetime
    failures: tuple[Occurrence, ...] = ()
    blocked: tuple[str, ...] = ()
    checked_at: datetime | None = None
    passed: bool | None = None
    streak: int = 0
    missed: int = 0
    loss: bool = False
    regression: bool = False
    deployment_block: bool = False
    excluded: tuple[deploys.Window, ...] = ()
    fixed_at: datetime | None = None
    retired_at: datetime | None = None
    quiet_through: datetime | None = None

    def later(self, by: timedelta) -> "SignalEvidence":
        """The same evidence once this time has passed and nothing new came."""
        end = self.end + by
        quiet = self.quiet_through + by if self.quiet_through else None
        return replace(self, end=end, since=max(self.since, end - _WEEK), quiet_through=quiet)


CRITICAL = "critical"
_MINUTE = timedelta(minutes=1)
_HOUR = timedelta(hours=1)
_WEEK = 7 * rules.DAY


@dataclass(frozen=True)
class SignalPolicy:
    """Trial defaults for replay. Only the high lines come from the sysadmin's settings."""

    lines: rules.Lines = rules.Lines()
    version: int = 1
    recent: timedelta = _HOUR
    failures: int = 2
    window: timedelta = 6 * _HOUR
    intervals: int = 3
    quiet: timedelta = rules.DAY
    outage_window: timedelta = 5 * _MINUTE
    outage_failures: int = 3
    outage_quiet: timedelta = _HOUR
    repeat_days: int = 3
    shared_units: int = rules.WORK_SPREAD
    critical_units: int = 3
    failed_runs: int = 2
    missed_runs: int = 2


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

    def later(self, by: timedelta) -> "RouteEvidence":
        """The same evidence once this time has passed and nobody read the route. by: whole minutes."""
        end = self.end + by
        known = None if self.available is None else answered(self.minutes, end)
        return replace(self, end=end, since=max(self.since, end - _WEEK), available=known)


def answered(minutes: tuple[latency.Minute, ...], end: datetime) -> bool:
    """Whether no request of the route failed in the window before this time."""
    return not any(m.failures and m.start >= end - LatencyPolicy().window for m in minutes)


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
    # Priority without a weekly investigation or an owner override. Neither authorizes a fix.
    signal_priority: str | None = None
    last_failure: datetime | None = None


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


def _route(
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
    initial = previous is None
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
    if initial and not fresh and pending is None:
        return None
    if (
        previous
        and previous.status == "expired"
        and not fresh
        and pending is None
        and evidence.available
        and not sample.failures
    ):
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
    if evidence.settled and evidence.available and not sample.failures:
        clean = _covered(evidence, policy.window, policy)
        if clean and not clean.slow and not clean.failures and clean.reads >= policy.recovery_reads:
            return replace(result, status="expired", reason="recovered", reset=end)
        day = _covered(evidence, policy.quiet, policy)
        if day and not day.slow:
            reason = "quiet" if day.reads else "no_traffic"
            return replace(result, status="expired", reason=reason, reset=end)
    return result


def _during_deploy(at: datetime, evidence: SignalEvidence) -> bool:
    return any(window.start <= at <= window.end for window in evidence.excluded)


def _history(evidence: SignalEvidence) -> tuple[Occurrence, ...]:
    """Use the first report of an operation, even if a second service reports it later."""
    operations: dict[str, Occurrence] = {}
    anonymous: list[Occurrence] = []
    for failure in evidence.failures:
        if failure.at > evidence.end:
            continue
        if evidence.kind not in ("event", "monitoring", "repair") and _during_deploy(failure.at, evidence):
            continue
        if not failure.operation:
            anonymous.append(failure)
            continue
        first = operations.get(failure.operation)
        if first is None:
            operations[failure.operation] = failure
        else:
            operations[failure.operation] = Occurrence(
                min(first.at, failure.at), failure.operation, tuple(sorted(set(first.units + failure.units)))
            )
    ordered = sorted((*anonymous, *operations.values()), key=lambda item: item.at)
    return tuple(f for f in ordered if evidence.fixed_at is None or f.at > evidence.fixed_at)


@dataclass(frozen=True)
class _Signal:
    """The current episode and the longer history that survives a successful check."""

    evidence: SignalEvidence
    previous: Decision | None
    policy: SignalPolicy
    history: tuple[Occurrence, ...]
    current: tuple[Occurrence, ...]
    result: Decision

    def active(self, reason: str, level: str = rules.NORMAL) -> Decision:
        return replace(self.result, status="active", reason=reason, priority=level, signal_priority=level)

    def unknown(self) -> Decision:
        return replace(self.result, status="unknown", reason="coverage", last_known=self.previous)

    def expired(self, reason: str, at: datetime) -> Decision:
        return replace(self.result, status="expired", reason=reason, reset=at)

    def quiet(self, duration: timedelta) -> Decision | None:
        """Do not credit unreported time, including a gap before the current coverage began."""
        end = min(self.evidence.end, self.evidence.quiet_through or self.evidence.end)
        start = deploys.covered_since(end, duration, self.evidence.excluded)
        if self.result.last_failure and self.result.last_failure > start:
            return None
        if self.evidence.since > start:
            return self.unknown()
        return self.expired("quiet", end)


def _independent(failures: tuple[Occurrence, ...], start: datetime) -> tuple[Occurrence, ...]:
    return tuple(f for f in failures if f.operation and f.at > start)


def _units(failures: tuple[Occurrence, ...], start: datetime) -> set[str]:
    return {unit for f in failures if f.at > start for unit in f.units if unit}


def _high(signal: _Signal) -> bool:
    """Measure the latest run from failure to failure. A silent hour never lengthens it."""
    lines = signal.policy.lines
    day = signal.evidence.end - rules.DAY
    if len(_independent(signal.current, day)) >= lines.per_day or len(_units(signal.current, day)) >= lines.spread:
        return True
    last = signal.current[-1].at
    if (last - signal.current[0].at) // _HOUR < lines.hours:
        return False
    start = deploys.covered_since(last, timedelta(hours=lines.hours), signal.evidence.excluded)
    newer = last
    for failure in reversed(signal.current):
        at = failure.at
        if newer - at > rules.GAP:
            break
        if at <= start:
            return True
        newer = at
    return False


def _defect_level(signal: _Signal) -> str | None:
    """A shared work pattern still needs a current defect. A weekly investigation is separate."""
    end, policy = signal.evidence.end, signal.policy
    if not signal.current or signal.current[-1].at <= end - policy.recent:
        return None
    # A batch without operation IDs proves when a failure happened, not how many failed.
    if len(_independent(signal.current, end - policy.recent)) < policy.failures:
        hours = {
            f.at.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
            for f in signal.current
            if f.at > end - policy.window
        }
        if len(hours) < policy.intervals:
            return None
    level = rules.HIGH if _high(signal) else rules.NORMAL
    previous = signal.previous
    if previous and signal.current[-1].at <= previous.end:
        # A settings edit or a late report cannot promote an old failure.
        if level == rules.HIGH or previous.signal_priority is None:
            return previous.signal_priority
    return level


def _repeat_days(signal: _Signal, anchor: datetime) -> bool | None:
    """Keep the original day boundaries, but drop each occurrence as it leaves the rolling week."""
    oldest = signal.evidence.end - _WEEK
    days = {(anchor - f.at) // rules.DAY for f in _independent(signal.history, oldest) if f.at <= anchor}
    if 0 not in days or len(days) < signal.policy.repeat_days:
        return None if signal.evidence.since > oldest else False
    earliest_day = sorted(days)[signal.policy.repeat_days - 1]
    start = max(oldest, anchor - (earliest_day + 1) * rules.DAY)
    return True if signal.evidence.since <= start else None


def _defect(signal: _Signal) -> Decision:
    evidence, previous, policy = signal.evidence, signal.previous, signal.policy
    shared = evidence.kind != rules.WORK or len(_units(signal.history, evidence.end - _WEEK)) >= policy.shared_units
    level = _defect_level(signal) if shared else None
    result = signal.active(evidence.kind, level) if level else signal.result
    fresh = _independent(signal.current, previous.end if previous else evidence.end - policy.recent)
    if shared and fresh:
        last = fresh[-1].at
        anchor = last.replace(second=0, microsecond=0)
        if anchor < last:
            anchor += _MINUTE
        if _repeat_days(signal, anchor):
            return replace(result, status="active", reason="repeat", priority=rules.HIGH, repeat=anchor)
    repeat = previous.repeat if previous else None
    if repeat and (not evidence.fixed_at or evidence.fixed_at < repeat):
        held = _repeat_days(signal, repeat)
        if held and shared:
            return replace(result, status="active", reason="repeat", priority=rules.HIGH, repeat=repeat)
        if held is None:
            return replace(result, repeat=repeat) if level else signal.unknown()
    if level:
        return result
    if evidence.since > evidence.end - policy.window:
        return signal.unknown()
    return signal.quiet(policy.quiet) or result


def _setup(signal: _Signal) -> Decision:
    if signal.evidence.passed is False:
        return signal.active("setup")
    if signal.evidence.checked_at is not None and signal.evidence.passed is None:
        return signal.unknown()
    return signal.quiet(signal.policy.quiet) or signal.active("setup_unchecked")


def _outage(signal: _Signal) -> Decision:
    policy, evidence = signal.policy, signal.evidence
    if evidence.passed is False:
        return signal.active("outage")
    if expired := signal.quiet(policy.outage_quiet):
        return expired
    start = evidence.end - policy.outage_window
    recent = _independent(signal.current, start)
    previous = signal.previous
    if len(recent) >= policy.outage_failures and (not previous or recent[-1].at > previous.end):
        return signal.active("outage")
    if (
        previous
        and previous.signal_priority
        and previous.last_failure
        and previous.reset == signal.result.reset
        and signal.result.last_failure
        and signal.result.last_failure > start
        and signal.result.last_failure - previous.last_failure < policy.outage_window
    ):
        return signal.active("outage")
    return signal.result


def _scheduled(signal: _Signal) -> Decision:
    evidence, previous = signal.evidence, signal.previous
    if evidence.streak >= signal.policy.failed_runs and (
        not previous or previous.signal_priority or (evidence.checked_at and evidence.checked_at > previous.end)
    ):
        return signal.active("scheduled")
    return signal.result


def _event(signal: _Signal) -> Decision:
    return signal.active("event")


def _repair(signal: _Signal) -> Decision:
    return signal.active("repair")


def _impact(signal: _Signal) -> Decision:
    if signal.evidence.blocked or signal.evidence.deployment_block:
        return signal.result
    return signal.expired("recovered", signal.evidence.end)


def _monitoring(signal: _Signal) -> Decision:
    missed = signal.evidence.missed
    level = rules.HIGH if not missed or missed >= signal.policy.missed_runs else rules.NORMAL
    return signal.active("monitoring", level)


@dataclass(frozen=True)
class Registration:
    """Source contracts. A scheduled owner supplies its actual interval and timeout with each deadline."""

    key: str
    source: str
    interval: timedelta | Literal["schedule"]
    rule: Callable[..., Decision | None]
    recovery: str
    owner: str

    def __post_init__(self) -> None:
        if not all((self.key, self.source, self.recovery, self.owner)) or not callable(self.rule):
            raise errors.Fault("Each health signal needs a key, source, rule, recovery test and owner.")
        if self.interval != "schedule" and (not isinstance(self.interval, timedelta) or self.interval <= timedelta()):
            raise errors.Fault("Each health signal needs a reporting interval.")


SIGNALS = {
    "latency": Registration("installation/method/route", "edge", _MINUTE, _route, "traffic", "planner"),
    "defect": Registration("service/signature", "service_problem", _MINUTE, _defect, "operation", "planner"),
    "work": Registration("service/signature", "service_problem", _MINUTE, _defect, "operation", "operator"),
    "setup": Registration(
        "service/setting or installation/permission/level", "settings", 5 * _MINUTE, _setup, "check", "operator"
    ),
    "outage": Registration("dependency/operation", "outside", _MINUTE, _outage, "local_retry", "dependency"),
    "scheduled": Registration("service/check", "health_check", "schedule", _scheduled, "run", "planner"),
    "event": Registration("service/check", "health_check", "schedule", _event, "reconciliation", "planner"),
    "repair": Registration("issue/attempt", "repair", _MINUTE, _repair, "outcome", "operator"),
    "monitoring": Registration("source", "coverage", _MINUTE, _monitoring, "coverage", "planner"),
    "impact": Registration("cause or task", "health_impact", _MINUTE, _impact, "release", "tasks"),
}


def _symptom(signal: _Signal, as_of: datetime, was_unknown: bool) -> Decision | None:
    evidence, previous = signal.evidence, signal.previous
    kind, end = evidence.kind, evidence.end
    if evidence.retired_at and evidence.retired_at <= as_of and kind in ("scheduled", "event", "monitoring"):
        if previous and previous.status == "expired":
            return previous
        return signal.expired("retired", evidence.retired_at)
    if kind == "event":
        if evidence.loss:
            return signal.active("loss", CRITICAL)
        if (
            previous
            and previous.reason == "loss"
            and not (
                evidence.passed
                and evidence.checked_at
                and evidence.checked_at > (previous.last_failure or previous.end)
            )
        ):
            return previous
    if kind != "monitoring" and (as_of >= evidence.valid_until or evidence.missed):
        if kind == rules.SETUP and previous and previous.status == "expired" and not signal.result.last_failure:
            # A check that is asked only while a problem is open (setup_feed) goes out of date once it is over.
            # Without a new failure that is no reason to open it again.
            return previous
        return signal.unknown()
    if kind == "impact":
        if not was_unknown and (not previous or previous.status == "expired"):
            return previous
        return SIGNALS[kind].rule(signal)
    checked = evidence.checked_at
    if checked is not None and evidence.passed is True and not signal.result.last_failure:
        if previous and previous.status == "expired":
            if kind == rules.SETUP and previous.reset and any(f.at > previous.reset for f in signal.history):
                # This check answers a failure after the last recovery. Move the recovery past it, or the failure
                # counts as new again once the check is out of date.
                return signal.expired("recovered", checked)
            return previous
        if not previous and not signal.history and not was_unknown:
            return None
        if not previous or not previous.repeat:
            return signal.expired("recovered", checked)
    failing = evidence.passed is False and checked is not None
    if not signal.current and not failing and not evidence.streak and not (previous and previous.repeat):
        if kind in rules.KINDS and signal.result.last_failure and signal.result.last_failure < evidence.since:
            duration = signal.policy.outage_quiet if kind == "outage" else signal.policy.quiet
            return signal.quiet(duration) or signal.unknown()
        if not previous or previous.status == "expired":
            return previous
        if previous.reason == "blocked" and not (evidence.blocked or evidence.deployment_block):
            return signal.expired("recovered", end)
        if kind in ("scheduled", "event", "repair", "monitoring"):
            return signal.unknown()
    return SIGNALS[kind].rule(signal)


def _signal(
    evidence: SignalEvidence, previous: Decision | None, policy: SignalPolicy, as_of: datetime
) -> Decision | None:
    end, kind = evidence.end, evidence.kind
    if kind not in SIGNALS or kind == "latency":
        raise errors.Fault("The health signal has no rule.")
    if evidence.since > end or end > as_of or (evidence.checked_at and evidence.checked_at > as_of):
        raise errors.Fault("The health measurements are out of order.")
    # A delayed report can expose a hole before the previous boundary. Do not roll back
    # a recovery or let that source stop every other signal in the pass.
    if (previous and previous.end > end) or (evidence.fixed_at and evidence.fixed_at > end):
        end = max(end, previous.end if previous else end)
        evidence = replace(evidence, valid_until=as_of)
    was_unknown = previous is not None and previous.status == "unknown"
    if previous and was_unknown:
        previous = previous.last_known
    if kind in ("monitoring", "repair") and evidence.checked_at is None and evidence.passed is not None:
        # The owner's current state is itself the observation, even when the stream is down.
        evidence = replace(evidence, checked_at=end)
    history = _history(evidence)
    reset = previous.reset if previous else None
    if evidence.fixed_at is not None:
        reset = max(reset or evidence.fixed_at, evidence.fixed_at)
    checked = evidence.checked_at
    prior_failure = previous.last_failure if previous and previous.status != "expired" else None
    if checked and (
        (reset and checked <= reset)
        or (kind in ("defect", "work", "outage", "scheduled") and _during_deploy(checked, evidence))
    ):
        evidence = replace(evidence, passed=None, checked_at=None, streak=0)
    elif checked and evidence.passed:
        # With no sequence to break a tie the failure wins.
        if prior_failure == checked or any(f.at == checked for f in history):
            evidence = replace(evidence, passed=None, checked_at=None)
        else:
            reset = checked
    current = tuple(f for f in history if f.at >= evidence.since and (reset is None or f.at > reset))
    times = (history[-1].at if history else None, checked if evidence.passed is False else None, prior_failure)
    last = max((at for at in times if at and (not reset or at > reset)), default=None)
    result = Decision(policy.version, "watching", "insufficient", end, reset=reset, last_failure=last)
    signal = _Signal(evidence, previous, policy, history, current, result)
    symptom = _symptom(signal, as_of, was_unknown)
    blocked = len({unit for unit in evidence.blocked if unit})
    if evidence.deployment_block or blocked:
        level = CRITICAL if evidence.deployment_block or blocked >= policy.critical_units else rules.HIGH
        if not symptom or symptom.priority != CRITICAL:
            return replace(
                symptom or result, end=end, status="active", priority=level, reason="blocked", last_known=None
            )
    if symptom and symptom.status == "active" and evidence.regression and symptom.priority == rules.NORMAL:
        return replace(symptom, priority=rules.HIGH, reason="regression")
    return symptom


def decide(
    evidence: RouteEvidence | SignalEvidence,
    previous: Decision | None,
    policy: LatencyPolicy | SignalPolicy | rules.Lines,
    as_of: datetime,
) -> Decision | None:
    """Replay one scope at its evidence boundary. The wall clock only checks the reporting deadline."""
    if isinstance(evidence, RouteEvidence) and isinstance(policy, LatencyPolicy):
        return SIGNALS["latency"].rule(evidence, previous, policy, as_of)
    if isinstance(evidence, SignalEvidence) and not isinstance(policy, LatencyPolicy):
        return _signal(evidence, previous, SignalPolicy(policy) if isinstance(policy, rules.Lines) else policy, as_of)
    raise errors.Fault("The health rule does not match the measurements.")
