"""The action and identity of a System Health decision, shared by comparison and live readers."""

from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, NAMESPACE_URL, uuid5

from meta_harness.events import following
from meta_harness.health import causes, policy, reading, rules

GENERATION = "freshness-1"
MINUTE = timedelta(minutes=1)
LEVELS = (None, rules.NORMAL, rules.HIGH, "critical")


@dataclass(frozen=True)
class Step:
    owner: str | None = None
    action: str | None = None
    reason: str = ""

    @property
    def claim(self) -> str | None:
        """Only a code recheck can lead to assessment, and only when its inputs changed."""
        return "assess" if self == REASSESS else self.action


REASSESS = Step("muxxy", "recheck", "assessment")
CHECK_ISSUE = Step("muxxy", "assess", "existing_issue")
REGRESSION = Step("muxxy", "assess", "regression")


@dataclass(frozen=True)
class Record:
    key: str
    source: str
    kind: str
    signature: str
    episode: UUID
    opened_at: datetime
    evaluated_at: datetime
    valid_until: datetime
    decision: policy.Decision
    step: Step
    peak: str | None
    revision: int = 1
    members: tuple[str, ...] = ()
    blocked: tuple[str, ...] = ()
    settled: policy.Decision | None = None
    dismissed: bool = False
    dismissal_at: datetime | None = None
    prior_ask: str | None = None
    fix_at: str | None = None
    issue: str | None = None
    permission_episode: UUID | None = None
    ambiguous: bool = False

    def targets(self) -> tuple[str, ...]:
        """Slow routes share a heading, never a command. A permission change covers its whole group."""
        return (self.key,) if self.kind == "latency" else self.members

    def selection(self) -> tuple[Any, ...]:
        """Count changes alone do not invalidate a selection. A different task, issue or permission does."""
        return (
            self.episode,
            self.signature,
            self.kind,
            self.decision.version,
            self.decision.status,
            self.decision.priority,
            self.decision.reason,
            self.step,
            self.members,
            self.blocked,
            self.dismissed,
            self.dismissal_at,
            self.issue,
            self.fix_at,
            self.ambiguous,
        )

    def current(self, now: datetime) -> "Record":
        """A decision stands until something changes or its own deadline passes. So it cannot authorize work once that
        deadline has passed, or while the planner does not hear the event stream: a change may not have come."""
        if self.decision.status == "expired":
            return self
        heard = following.hears()
        if heard and now < self.valid_until:
            return self
        last = self.decision.last_known if self.decision.status == "unknown" else self.decision
        reason = "overdue" if heard else "not_heard"
        unknown = policy.Decision(self.decision.version, "unknown", reason, self.decision.end, last_known=last)
        return replace(self, step=Step(), decision=unknown)


def _dismissed(row: dict[str, Any], prior: Record | None, priority: str | None, now: datetime) -> bool:
    if row.get("state") != rules.DISMISSED:
        return False
    until = reading.at({"time_utc": (row.get("dismissed") or {}).get("until")})
    if until is None:
        return True
    if (
        prior
        and not prior.dismissed
        and prior.dismissal_at
        and prior.dismissal_at == reading.at({"time_utc": row["dismissed"].get("at")})
    ):
        return False
    previous = prior.decision.priority if prior else row.get("priority")
    raised = priority in (rules.HIGH, "critical") and LEVELS.index(priority) > LEVELS.index(previous)
    return now < until and not raised


def matches(check: dict[str, Any] | None, key: str, episode: UUID) -> bool:
    """A verdict belongs to one occurrence of a fault, even when several share a log signature."""
    return bool(check and check.get("key") == key and check.get("episode") == str(episode))


def _next(
    kind: str,
    answer: policy.Decision,
    row: dict[str, Any],
    filing: str,
    opened: datetime,
    now: datetime,
    confirmed: bool,
    fix_at: str | None,
    check: dict[str, Any],
) -> Step:
    """Only ask for a specific decision after exhausting safe automatic steps. Severity alone never asks."""
    if answer.status != "active":
        return Step()
    if kind == rules.SETUP and confirmed and causes.of({"kind": kind, "fix_at": fix_at}):
        return Step("person", "settings", "permission_or_setting")
    if kind in ("monitoring", "event", "impact", "scheduled", "repair", rules.OUTAGE, rules.SETUP):
        return Step("muxxy", "recheck", kind)
    if kind == rules.WORK or answer.reason == "repeat":
        return Step("muxxy", "investigate", "pattern")
    if (row.get("fix") or {}).get("deployed_at"):
        # The verification clock must independently confirm the return before a check can spend.
        if (
            confirmed
            and filing != "off"
            and not row.get("pattern")
            and (not row.get("held") or row.get("state") == rules.REGRESSED)
        ):
            return REGRESSION
        return Step("muxxy", "recheck", "evidence")
    at = reading.at({"time_utc": check.get("at")})
    current = at is not None and opened <= at <= now
    issue = row.get("issue")
    eligible_issue = (
        confirmed
        and filing != "off"
        and answer.priority in (rules.HIGH, policy.CRITICAL)
        and not row.get("pattern")
        and issue
        and not issue.get("missing")
        and not issue.get("closed_as")
        and not issue.get("held_by")
    )
    bug = current and check.get("verdict") == rules.BUG
    if issue and row.get("state") in (rules.FILED, rules.FIXING) and not bug:
        # The switch links the issue, not the unscoped verdict. Follow permits work, so wait for a new bug.
        if not eligible_issue or row.get("held"):
            return Step("muxxy", "recheck", "evidence")
        return REASSESS if current else CHECK_ISSUE
    if row.get("goal_id") or row.get("state") in (rules.FIXING, rules.FIX_MERGED):
        # Following a repair permits intake and dispatch. An existing goal cannot supply missing evidence.
        if not confirmed:
            return Step("muxxy", "recheck", "evidence")
        return Step("muxxy", "follow", "existing_work")
    if issue:
        # A hold is not a request to retry. Only a later failure can justify asking about a different repair.
        stopped = [
            reading.at({"time_utc": (row.get(name) or {}).get("at")})
            for name in ("left_out", "goal_ended", "regressed")
        ]
        changed = max((at for at in stopped if at), default=None)
        latest = answer.sample.last_slow if answer.sample else answer.last_failure
        if (
            eligible_issue
            and bug
            and "send" in (row.get("buttons") or ())
            and changed
            and latest
            and changed < latest <= now
            and latest >= opened
        ):
            return Step("person", "send", "new_failure_after_repair")
        if row.get("held") or not confirmed or row.get("pattern"):
            return Step("muxxy", "recheck", "held")
        return Step("muxxy", "follow", "existing_work")
    if not confirmed or not row or filing == "off" or answer.priority not in (rules.HIGH, "critical"):
        return Step("muxxy", "recheck", "evidence")
    if not current:
        return Step("muxxy", "assess", "new_episode")
    if row.get("held") or row.get("pattern"):
        return Step("muxxy", "recheck", "unconfirmed_or_held")
    if "file_issue" not in (row.get("buttons") or ()):
        return Step("muxxy", "recheck", "not_eligible")
    if check.get("verdict") != rules.BUG:
        return REASSESS
    if filing == "ask":
        return Step("person", "file", "manual_approval")
    if filing == "automatic":
        return Step("muxxy", "file", "confirmed")
    return Step()


def result(
    key: str,
    source: str,
    kind: str,
    answer: policy.Decision,
    prior: Record | None,
    now: datetime,
    deadline: datetime,
    *,
    row: dict[str, Any],
    filing: str,
    signature: str = "",
    fix_at: str | None = None,
    blocked: tuple[str, ...] = (),
    settled: policy.Decision | None = None,
    confirmed: bool = False,
) -> Record:
    """Keep episode identity across gaps. A new failure after expiry cannot reuse a verdict or peak."""
    last = prior.decision if prior else None
    if last and last.status == "unknown":
        last = last.last_known
    new = last is not None and last.status == "expired" and answer.status in ("watching", "active")
    opened = now if new or not prior else prior.opened_at
    episode = (
        uuid5(NAMESPACE_URL, ":".join((GENERATION, key, opened.isoformat()))) if new or not prior else prior.episode
    )
    peak = max(answer.priority, prior.peak if prior and not new else None, key=LEVELS.index)
    dismissed = _dismissed(row, prior, answer.priority, now)
    dismissal_at = reading.at({"time_utc": (row.get("dismissed") or {}).get("at")})
    until = reading.at({"time_utc": (row.get("dismissed") or {}).get("until")})
    if deadline <= now:
        # The evidence is out of date already, and the decision says so. Only new evidence changes that.
        deadline = policy.NO_DEADLINE
    if dismissed and until:
        deadline = min(deadline, until)
    check = row.get("check") or {}
    if check.get("generation") != GENERATION or not matches(check, key, episode):
        check = {}
    step = (
        Step()
        if dismissed
        else _next(
            kind, answer, row, filing, opened, now, confirmed and (not blocked or kind == rules.SETUP), fix_at, check
        )
    )
    old = policy.action(row, filing) if row else None
    ask = old if isinstance(old, str) else old.id if old else None
    return Record(
        key,
        source,
        kind,
        signature,
        episode,
        opened,
        now,
        deadline,
        answer,
        step,
        peak,
        prior.revision if prior else 1,
        blocked=blocked,
        settled=settled,
        dismissed=dismissed,
        dismissal_at=dismissal_at,
        prior_ask=ask if ask != "card" else None,
        fix_at=fix_at,
        issue=(row.get("issue") or {}).get("ref"),
        permission_episode=prior.permission_episode if prior and not new and prior.fix_at == fix_at else None,
    )


def grouped(records: dict[str, Record], previous: dict[str, Record]) -> list[Record]:
    """Group concurrent slowdowns transitively, and group asks for the same permission. Keep each member's action."""
    buckets: dict[datetime, set[str]] = defaultdict(set)
    permissions: dict[str, set[str]] = defaultdict(set)
    dismissed: dict[tuple[str, str], set[str]] = defaultdict(set)
    scopes: dict[str, set[str]] = defaultdict(set)
    for key, row in records.items():
        if row.signature:
            scopes[row.signature].add(key)
        if row.dismissed and row.permission_episode and row.kind == rules.SETUP and row.fix_at and row.signature:
            # Undo the same shared choice together, separately from any live request for permission.
            dismissed[row.signature, row.fix_at].add(key)
        if row.decision.status != "active" or row.dismissed:
            continue
        if row.step.action == "settings" and row.fix_at:
            permissions[row.fix_at].add(key)
        if row.kind == "latency" and row.decision.sample:
            for interval in row.decision.sample.intervals:
                if interval >= row.decision.end - timedelta(hours=1):
                    buckets[interval].add(key)
    membership: dict[str, set[str]] = {}
    notices: dict[str, UUID] = {}
    # Keep the same inbox receipt when a new member sorts first or the original reporter recovers.
    for keys in permissions.values():
        existing = sorted(
            old.permission_episode or old.episode
            for key in keys
            if (old := previous.get(key))
            and old.episode == records[key].episode
            and old.fix_at == records[key].fix_at
            and (old.permission_episode or old.step.action == "settings")
        )
        identity = existing[0] if existing else records[min(keys)].episode
        notices.update(dict.fromkeys(keys, identity))
    for group in [*permissions.values(), *dismissed.values(), *(keys for keys in buckets.values() if len(keys) >= 3)]:
        joined = group.union(*(membership.get(k, set()) for k in group))
        for key in joined:
            membership[key] = joined
    found: list[Record] = []
    for key, item in sorted(records.items()):
        members = tuple(sorted(membership.get(key, {key})))
        # Operator choices still live on a log signature. A permission group can cover several
        # scopes together, but never offer a write that would also change an unrelated card.
        item = replace(item, members=members, permission_episode=notices.get(key, item.permission_episode))
        ambiguous = not scopes[item.signature].issubset(item.targets())
        if ambiguous != item.ambiguous:
            item = replace(item, ambiguous=ambiguous)
        if ambiguous and item.step.claim in ("file", "send", "assess", "follow"):
            item = replace(item, step=Step("muxxy", "recheck", "shared_signature"))
        prior = previous.get(key)
        if prior and item.selection() != prior.selection():
            item = replace(item, revision=prior.revision + 1)
        found.append(item)
    return found
