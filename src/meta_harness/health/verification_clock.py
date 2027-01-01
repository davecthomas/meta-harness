"""Compare a deployed fix with settled evidence. Nothing here changes a tracker or a live problem.

The caller resolves versions: stamp an observation with the fix deployment only if the serving
version contains it. Supply the retained week for the policy's rolling tests, including earlier
minutes on a replay. The checkpoint, not the oldest retained observation, owns elapsed time.
"""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from itertools import pairwise
from typing import Literal

import psycopg
from psycopg.types.json import Jsonb
from pydantic import TypeAdapter

from meta_harness import errors
from meta_harness.health import deploys, latency, policy, rules

_MINUTE = timedelta(minutes=1)


@dataclass(frozen=True)
class Fix:
    scoped_key: str
    deployment: str
    deployed_at: datetime
    kind: Literal["defect", "setup", "outage", "scheduled", "latency"]
    registered: bool = True
    version: int = 1


@dataclass(frozen=True)
class Check:
    """A matching test, execution, exact repeat or final failure. No answer supplies no check."""

    scoped_key: str
    deployment: str
    at: datetime
    passed: bool
    operation: str | None = None
    sequence: int | None = None
    version: int = 1


@dataclass(frozen=True)
class Traffic:
    deployment: str
    minute: latency.Minute


@dataclass(frozen=True)
class Evidence:
    """Continuous coverage (since, end] and the owner's current facts.

    Stop end at the last settled boundary (a minute boundary for routes). Report a newer veto
    as provisional_failure. A missed deadline freezes the clock. Backfill from the saved
    boundary, or name the end of an irrecoverable gap in lost_through. History holds this
    scope's qualifying pre-fix failures from the same covered measurement series.
    """

    since: datetime
    end: datetime
    valid_until: datetime
    checks: tuple[Check, ...] = ()
    minutes: tuple[Traffic, ...] = ()
    history: tuple[datetime, ...] = ()
    excluded: tuple[deploys.Window, ...] = ()
    lost_through: datetime | None = None
    blocked: bool = False
    loss: bool = False
    available: bool | None = None
    provisional_failure: bool = False


@dataclass(frozen=True)
class Clock:
    fix: Fix
    through: datetime
    reset_at: datetime
    credited: timedelta = timedelta()
    longest_gap: timedelta = timedelta()
    lost_through: datetime | None = None
    passed_at: datetime | None = None
    streak: int = 0
    decision: policy.Decision | None = None
    regressed_at: datetime | None = None
    verified_at: datetime | None = None
    verified_duration: timedelta | None = None
    quiet_only: bool = False
    reason: str = "time"
    reset_sequence: int | None = None
    passed_sequence: int | None = None

    def needs(self) -> timedelta:
        """How much more covered time the fix needs, for a clock that waits for nothing but time. A clock that passed
        its longest gap by the least amount has enough (`_enough_time`)."""
        return max(rules.DAY, self.longest_gap + timedelta.resolution) - self.credited

    @property
    def verified(self) -> bool:
        """A past verification is not a current all-clear when coverage or ownership changed."""
        return self.reason in ("tested", "quiet_only")

    @property
    def regression(self) -> bool:
        """A prior regression stays in history, but cannot make a quiet symptom active."""
        return self.reason != "coverage" and self.decision is not None and self.decision.status == "active"


def _covered(start: datetime, end: datetime, excluded: tuple[deploys.Window, ...]) -> timedelta:
    """Credit each piece outside the union of restart windows exactly once."""
    elapsed = timedelta()
    for window in sorted(excluded, key=lambda w: w.start):
        if window.start >= end:
            break
        if window.end > start:
            elapsed += max(timedelta(), window.start - start)
            start = window.end
    return elapsed + max(timedelta(), end - start)


def _inside(at: datetime, evidence: Evidence) -> bool:
    return any(w.start <= at <= w.end for w in evidence.excluded)


def _gap(fix: Fix, evidence: Evidence) -> timedelta:
    failures = sorted(
        at
        for at in evidence.history
        if evidence.since < at < fix.deployed_at and (fix.kind == "setup" or not _inside(at, evidence))
    )
    return max((_covered(a, b, evidence.excluded) for a, b in pairwise(failures)), default=timedelta())


def _restart(clock: Clock, at: datetime) -> Clock:
    """Forget tests through a failure or lost interval, never the deployment's regression receipt."""
    return Clock(
        clock.fix,
        at,
        at,
        longest_gap=clock.longest_gap,
        lost_through=clock.lost_through,
        regressed_at=clock.regressed_at,
    )


def _assessed(clock: Clock, answer: policy.Decision | None) -> Clock:
    first = clock.regressed_at
    if answer and answer.status == "active" and first is None:
        first = answer.end
    return replace(clock, decision=answer, regressed_at=first)


def _enough_time(clock: Clock, credit: timedelta) -> bool:
    return credit >= rules.DAY and credit > clock.longest_gap


def _order(check: Check) -> tuple[datetime, int | float, bool]:
    """Only a known, later sequence can prove a pass followed a failure at the same time."""
    sequence: int | float | None = check.sequence
    if sequence is None:
        sequence = float("-inf") if check.passed else float("inf")
    return check.at, sequence, not check.passed


def _checks(clock: Clock, evidence: Evidence, limits: policy.SignalPolicy) -> Clock | None:
    fix = clock.fix
    start = clock.lost_through or fix.deployed_at
    # A direct check may have left the feed by the time an earlier failure arrives.
    # Put the saved pass back in occurrence order so only a later failure discards it.
    supplied = evidence.checks
    saved = None
    if clock.passed_at:
        saved = Check(
            fix.scoped_key, fix.deployment, clock.passed_at, True, sequence=clock.passed_sequence, version=fix.version
        )
        supplied = (*supplied, saved)
    checks = sorted(
        {
            c
            for c in supplied
            if c.scoped_key == fix.scoped_key
            and c.deployment == fix.deployment
            and c.version == fix.version
            and start < c.at <= evidence.end
            and (fix.kind == "setup" or not _inside(c.at, evidence))
        },
        key=_order,
    )
    failures = tuple(policy.Occurrence(c.at, c.operation) for c in checks if not c.passed)
    facts = policy.SignalEvidence(
        fix.kind,
        evidence.end,
        evidence.since,
        evidence.valid_until,
        failures=failures,
        fixed_at=start,
        excluded=evidence.excluded,
    )
    # The checkpoint bounds elapsed time, not which observations we have seen.
    reset = _order(Check(fix.scoped_key, fix.deployment, clock.reset_at, False, sequence=clock.reset_sequence))
    recovered = clock.decision.reset if clock.decision else None
    seen: set[str] = set()
    retained_streak = 0
    for check in checks:
        if not check.passed and check.operation:
            if check.operation in seen:
                continue
            seen.add(check.operation)
        order = _order(check)
        if check.at <= evidence.since:
            if not check.passed and order > reset:
                return None
            continue
        if order < reset and recovered and check.at <= recovered:
            continue
        retained_streak = 0 if check.passed else retained_streak + 1
        if order < reset:
            continue
        if check.passed and saved and clock.passed_at and order <= _order(saved):
            continue
        prior = clock.decision
        if prior and prior.end >= check.at:
            prior = None
        if order == reset:
            # A late earlier run can complete a streak. A shorter history cannot erase one.
            if not clock.streak or retained_streak <= clock.streak:
                continue
            clock = replace(clock, streak=retained_streak)
        elif check.passed:
            clock = replace(clock, passed_at=check.at, passed_sequence=check.sequence, streak=0)
        else:
            # A failed check restarts verification even when it does not meet Active.
            clock = replace(_restart(clock, check.at), streak=clock.streak + 1, reset_sequence=check.sequence)
        point = replace(facts, end=check.at, checked_at=check.at, passed=check.passed, streak=clock.streak)
        clock = _assessed(clock, policy.decide(point, prior, limits, check.at))
    last = clock.passed_at or (clock.reset_at if clock.streak else None)
    if clock.passed_at == clock.reset_at:
        # The signal policy has no sequences. Do not give it a tie we already resolved.
        facts = replace(facts, failures=tuple(f for f in failures if f.at != last))
    facts = replace(facts, checked_at=last, passed=bool(clock.passed_at) if last else None, streak=clock.streak)
    return _assessed(clock, policy.decide(facts, clock.decision, limits, evidence.end))


def _route(clock: Clock, evidence: Evidence, limits: policy.LatencyPolicy) -> Clock | None:
    """A late minute can make a later, already settled minute qualify for a restart."""
    fix = clock.fix
    start = clock.lost_through or fix.deployed_at
    first = start.replace(second=0, microsecond=0)
    if first < start:
        first += _MINUTE
    if first > evidence.end:
        return clock
    minutes = tuple(
        sorted(
            {
                t.minute
                for t in evidence.minutes
                if t.deployment == fix.deployment
                and t.minute.key == fix.scoped_key
                and t.minute.version == fix.version
                and first <= t.minute.start < evidence.end
                and not any(w.start < t.minute.start + _MINUTE and w.end >= t.minute.start for w in evidence.excluded)
            },
            key=lambda m: m.start,
        )
    )
    facts = policy.RouteEvidence(
        minutes,
        evidence.since,
        evidence.end,
        evidence.valid_until,
        True,
        evidence.available,
        fixed_at=first,
        excluded=evidence.excluded,
    )
    for minute in minutes:
        end = minute.start + _MINUTE
        if end <= clock.reset_at or not (minute.slow or minute.failures):
            continue
        if minute.start < evidence.since:
            return None
        point = replace(facts, end=end)
        prior = clock.decision if clock.decision and clock.decision.end < end else None
        answer = policy.decide(point, prior, limits, end)
        if minute.failures or (minute.slow and answer and (answer.slow_priority or answer.repeat == end)):
            clock = _restart(clock, end)
        elif (
            answer
            and answer.status == "unknown"
            and evidence.since > first
            and not _enough_time(clock, _covered(end, evidence.end, evidence.excluded))
        ):
            # A missing lookback could hide a restart that still affects verification.
            return None
        elif end <= clock.through:
            continue
        clock = _assessed(clock, answer)
    if not clock.decision or clock.decision.end < evidence.end:
        clock = _assessed(clock, policy.decide(facts, clock.decision, limits, evidence.end))
    sample = latency.measure(
        tuple(m for m in minutes if m.start >= clock.reset_at),
        evidence.end - limits.window,
        evidence.end,
        limits.half_life,
    )
    if (
        evidence.available is True
        and evidence.since <= evidence.end - limits.window
        and sample.reads >= limits.recovery_reads
        and sample.share is not None
        and sample.share < limits.active_share
        and not sample.failures
        and (not clock.decision or clock.decision.status not in ("active", "unknown"))
    ):
        clock = replace(clock, passed_at=evidence.end)
    else:
        clock = replace(clock, passed_at=None)
    return clock


def advance(
    fix: Fix,
    evidence: Evidence,
    as_of: datetime,
    previous: Clock | None = None,
    *,
    routes: policy.LatencyPolicy = policy.LatencyPolicy(),
    signals: policy.SignalPolicy = policy.SignalPolicy(),
) -> Clock:
    """Evaluate a settled prefix without reading a database, a wall clock or a remote system."""
    if not fix.scoped_key or not fix.deployment or evidence.since > evidence.end or evidence.end > as_of:
        raise errors.Fault("The fix needs a scope, a deployment and ordered measurements.")
    clock = previous or Clock(fix, fix.deployed_at, fix.deployed_at)
    if clock.fix != fix:
        raise errors.Fault("The verification clock belongs to another fix.")
    clock = replace(clock, longest_gap=max(clock.longest_gap, _gap(fix, evidence)))
    if evidence.lost_through and (clock.lost_through or fix.deployed_at) < evidence.lost_through <= evidence.end:
        if clock.reset_at < evidence.lost_through:
            clock = _restart(clock, evidence.lost_through)
        clock = replace(clock, lost_through=evidence.lost_through)
    if (
        as_of >= evidence.valid_until
        or (evidence.since > clock.through and _covered(clock.through, evidence.since, evidence.excluded))
        or evidence.end < clock.through
        or (evidence.lost_through and evidence.lost_through > evidence.end)
        or (fix.kind == "latency" and evidence.available is None)
    ):
        return replace(clock, reason="coverage")
    replayed = _route(clock, evidence, routes) if fix.kind == "latency" else _checks(clock, evidence, signals)
    if replayed is None:
        return replace(clock, reason="coverage")
    clock = replayed
    credit = clock.credited + _covered(clock.through, evidence.end, evidence.excluded)
    clock = replace(clock, through=evidence.end, credited=credit)
    if evidence.blocked:
        return replace(clock, reason="blocked")
    if evidence.loss:
        return replace(clock, reason="loss")
    if evidence.provisional_failure:
        return replace(clock, reason="provisional")
    if not _enough_time(clock, credit):
        return replace(clock, reason="time")
    quiet_only = fix.kind == "defect" and not fix.registered and clock.passed_at is None
    if not quiet_only and clock.passed_at is None:
        return replace(clock, reason="traffic" if fix.kind == "latency" else "test")
    return replace(
        clock,
        verified_at=clock.verified_at or evidence.end,
        verified_duration=clock.verified_duration or credit,
        quiet_only=quiet_only,
        reason="quiet_only" if quiet_only else "tested",
    )


_CLOCK = TypeAdapter(Clock)


def record(conn: psycopg.Connection, generation: str, fix: Fix, evidence: Evidence, as_of: datetime) -> Clock:
    """Serialize the first pass and all later ones in the caller's decision transaction."""
    key = (generation, fix.scoped_key, fix.deployment)
    initial = Clock(fix, fix.deployed_at, fix.deployed_at)
    with conn.transaction():
        conn.execute(
            "INSERT INTO planner.health_verification (generation, scoped_key, deployment, checkpoint) "
            "VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
            (*key, Jsonb(_CLOCK.dump_python(initial, mode="json"))),
        )
        row = conn.execute(
            "SELECT checkpoint FROM planner.health_verification "
            "WHERE generation = %s AND scoped_key = %s AND deployment = %s FOR UPDATE",
            key,
        ).fetchone()
        assert row is not None
        previous = _CLOCK.validate_python(row[0])
        result = advance(fix, evidence, as_of, previous)
        if result != previous:
            conn.execute(
                "UPDATE planner.health_verification SET checkpoint = %s "
                "WHERE generation = %s AND scoped_key = %s AND deployment = %s",
                (Jsonb(_CLOCK.dump_python(result, mode="json")), *key),
            )
        return result
