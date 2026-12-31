"""Keep the decision that authorized a filing across awaits, splits and tracker retries.

The generation lock is held only for the check and local writes. A reply is recorded against
the original decision even if the next step is no longer allowed.
"""

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import psycopg
from psycopg.rows import class_row
from psycopg.types.json import Jsonb

from meta_harness import db, errors
from meta_harness.health import decision_store, decisions, replay_guard, rules, selection, settings
from meta_harness.health.decisions import GENERATION, Record
from meta_harness.trackers.base import DONE

PREFIX = "system-health:"
_selected = ContextVar[selection.Command | None]("health_selection", default=None)


class Stale(errors.NotNow):
    """The next step is no longer authorized. This is not a tracker or model failure."""

    def __init__(self) -> None:
        super().__init__(selection.CHANGED)


@contextmanager
def selected(command: selection.Command | None) -> Iterator[None]:
    """Bind the caller's selection, including an unversioned legacy press, to this request only."""
    token = _selected.set(command)
    try:
        yield
    finally:
        _selected.reset(token)


@dataclass(frozen=True)
class Permit:
    signature: str
    action: str
    record: Record | None
    config: settings.Settings | None = None
    claimed: datetime | None = None
    verification: dict[str, Any] | None = None
    run_id: UUID | None = None
    manual: bool = False
    legacy_link: Record | None = None
    rollback: selection.Rollback | None = None

    @property
    def finishing(self) -> bool:
        """Finding a deployment and confirming success do not require the problem to recur."""
        return self.verification is not None and self.action in ("wait", "verify")

    @property
    def filing_key(self) -> str:
        """Do not reuse a previous episode's paid preparation or unfinished split."""
        suffix = f":{self.record.episode}" if self.record else ""
        return f"{PREFIX}{self.signature}{suffix}"

    @property
    def issue_to_check(self) -> str | None:
        """The filing pass may check an existing issue, but never a deployment's regression."""
        if self.action == "assess" and self.record and self.verification is None:
            return self.record.issue
        return None

    def matches(self, check: dict[str, Any] | None) -> bool:
        """A signature can outlive its episode and can name more than one scope."""
        if not self.record:
            return True
        return decisions.matches(check, self.record.key, self.record.episode)

    def _rollback(
        self, conn: psycopg.Connection, generation: decision_store.Generation, *, initial: dict[str, Any] | None = None
    ) -> None:
        """Recheck the live legacy policy, never the parallel decision used for repair links."""
        from meta_harness.health import filing, store

        if not self.run_id or not generation.switched_at:
            raise Stale()
        if self.action != "summary" and (
            not self.config or self.config != settings.current() or filing.refusal(self.config)
        ):
            raise Stale()
        if self.action == "retry":
            if not self.legacy_link:
                raise Stale()
            linked = decision_store.locked(conn, [self.legacy_link.key])
            if (
                not linked
                or linked[0].episode != self.legacy_link.episode
                or linked[0].signature != self.signature
                or linked[0].issue != self.legacy_link.issue
                or not replay_guard.legacy_repair(conn, linked[0], generation, manual=self.manual)
            ):
                raise Stale()
            return
        if not self.manual and not self.finishing and not replay_guard.legacy(conn, self.signature, generation):
            raise Stale()
        now = datetime.now(UTC)
        rows = [initial] if initial else store.locked_problems(conn, [self.signature], now)
        if not rows:
            raise Stale()
        (row,) = rows
        if self.action == "summary":
            if not store.applying(row) or not store.summarized(row):
                raise Stale()
            return
        if not self.rollback or not self.rollback.allows(self.run_id, row, self.action):
            raise Stale()
        if self.action in ("wait", "verify"):
            from meta_harness.health import fix_feed

            if not self.verification or not fix_feed.same_fix(row, self.verification):
                raise Stale()
            deployed = row["deployed_at"]
            if (self.action == "verify") != bool(deployed) or (
                deployed and store.seen_after(conn, self.signature, deployed)
            ):
                raise Stale()
        if self.action == "file":
            if initial is None and (not self.claimed or row["filing_since"] != self.claimed):
                raise Stale()
            if not self.manual and (
                not self.config
                or self.config.file_issues != filing.AUTOMATIC
                or row["state"] != rules.SUGGESTED
                or row["priority"] != rules.HIGH
                or store.pattern(row)
                or row["last_seen"] < filing._deployed(conn, now)
            ):
                raise Stale()

    def require(self, conn: psycopg.Connection) -> None:
        """Check the same selection, the live settings and the current holds before a side effect."""
        from meta_harness.health import filing, store

        generation = decision_store.generation(conn, lock=True)
        if generation.run_id != self.run_id:
            raise Stale()
        if not self.record:
            if generation.live != "legacy":
                raise Stale()
            if not replay_guard.unguarded(generation):
                self._rollback(conn, generation)
            return
        if generation.live != GENERATION:
            raise Stale()
        found = decision_store.locked(conn, [self.record.key])
        if not found or found[0].selection() != self.record.selection() or found[0].revision != self.record.revision:
            raise Stale()
        now = datetime.now(UTC)
        current = found[0].current(now, generation.completed_at)
        if not self.manual and not self.finishing and not replay_guard.fresh(current, generation):
            raise Stale()
        if current.ambiguous or not decision_store.covers_signatures(conn, [current.signature], [current.key]):
            raise Stale()
        if self.verification is not None:
            from meta_harness.health import fix_feed

            if (
                self.action not in ("verify", "regress", "assess", "wait")
                or self.verification.get("signature") != current.signature
                or self.verification.get("issue_ref") != current.issue
                or (self.action == "wait" and not fix_feed.current_fix(conn, self.verification))
                or fix_feed.gate(conn, self.verification, now, claimed=self.claimed) != self.action
            ):
                raise Stale()
            if self.action != "assess":
                return
        if (
            current.signature != self.signature
            or current.decision.status != "active"
            or current.dismissed
            or current.blocked
        ):
            raise Stale()
        try:
            row = store._row(conn, self.signature)
        except store.NotFound as err:
            raise Stale() from err
        if row["state"] == rules.DISMISSED or row["issue_ref"] != current.issue:
            raise Stale()
        if self.action == "summary":
            return
        if self.claimed and row["filing_since"] != self.claimed:
            raise Stale()
        config = settings.current()
        if self.config != config or filing.refusal(config) or row["kind"] != rules.DEFECT:
            raise Stale()
        if self.action not in ("assess", "file", "send", "follow", "retry"):
            raise Stale()
        if self.action in ("send", "file", "retry"):
            check = store.checked(row)
            if not check or not self.matches(check) or check["verdict"] != rules.BUG:
                raise Stale()
            # A backfilled retry already has a generation on its verified repair link.
            if check.get("generation", GENERATION if self.action == "retry" else None) != GENERATION:
                raise Stale()
        if self.action == "send" or self.issue_to_check:
            if not current.issue or row.get("issue_missing_at") or row.get("issue_closed_at") or store.pattern(row):
                raise Stale()
            if not conn.execute(
                "SELECT 1 FROM planner.health_repair_issue WHERE generation=%s AND scoped_key=%s "
                "AND episode=%s AND ref=%s AND policy_version=%s AND revision<=%s",
                (GENERATION, current.key, current.episode, current.issue, current.decision.version, current.revision),
            ).fetchone():
                raise Stale()
        if self.action == "send":
            if (current.step.owner, current.step.action) != ("person", "send"):
                raise Stale()
            return
        if not store.labeled(row) or row.get("issue_missing_at"):
            raise Stale()
        if self.action == "retry":
            if row.get("issue_closed_at") or current.step.action not in ("file", "follow", "send"):
                raise Stale()
        elif current.step.claim != self.action:
            raise Stale()
        if self.action == "assess" and current.step == decisions.REGRESSION:
            if self.verification is None or self.claimed is None:
                raise Stale()
            return
        if self.action in ("assess", "file"):
            if row["last_seen"] < filing._deployed(conn, now):
                raise Stale()
            if self.issue_to_check:
                store.held(conn, [row])
                if (
                    current.step not in (decisions.CHECK_ISSUE, decisions.REASSESS)
                    or row["state"] not in (rules.FILED, rules.FIXING)
                    or row["deployed_at"]
                    or row["issue_held_by"]
                ):
                    raise Stale()
                return
            if current.issue or row["state"] != rules.SUGGESTED or row["goal_id"]:
                raise Stale()
            if self.action == "file":
                expected = filing.ASK if current.step.owner == "person" else filing.AUTOMATIC
                if filing.mode(config) != expected:
                    raise Stale()


_active = ContextVar[Permit | None]("health_filing", default=None)


@contextmanager
def working(permit: Permit) -> Iterator[None]:
    """Pass a single immutable identity through the shared builder and its parts."""
    token = _active.set(permit)
    try:
        yield
    finally:
        _active.reset(token)


def active() -> Permit | None:
    return _active.get()


def legacy() -> bool:
    """May a caller without a permit act on a health label? Only before the first switch."""
    with db.session() as conn:
        return replay_guard.unguarded(decision_store.generation(conn))


def claim(
    conn: psycopg.Connection,
    signature: str,
    action: str,
    *,
    manual: bool = False,
    config: settings.Settings | None = None,
    expected: Record | None = None,
    verification: dict[str, Any] | None = None,
) -> Permit:
    """Lock the exact manual selection or an unambiguous service decision. Never resolve an alias."""
    generation = decision_store.generation(conn, lock=True)
    command = _selected.get()
    if manual:
        if action not in ("file", "send") or generation.switched_at and not (command and command.selection):
            raise Stale()
        try:
            selection.require(conn, signature, command, action, now=datetime.now(UTC))
        except errors.NotNow as err:
            raise Stale() from err
    if generation.live == "legacy" and not expected:
        from meta_harness.health import store

        if replay_guard.unguarded(generation):
            return Permit(signature, action, None, manual=manual)
        if not generation.run_id or not (rows := store.locked_problems(conn, [signature], datetime.now(UTC))):
            raise Stale()
        if action != "summary" and not config:
            config = settings.current()
        permit = Permit(
            signature,
            action,
            None,
            config,
            run_id=generation.run_id,
            manual=manual,
            verification=verification,
            rollback=selection.Rollback.of(generation.run_id, rows[0]),
        )
        permit._rollback(conn, generation, initial=rows[0])
        if action == "file":
            # Save the identity of every new part even after rollback. A missing mapping cannot start a fix.
            matches = [r for r in decision_store.load(conn).values() if r.signature == signature]
            if len(matches) == 1 and not matches[0].ambiguous:
                permit = replace(permit, legacy_link=matches[0])
        return permit
    if generation.live != GENERATION:
        raise Stale()
    if action == "file" and not manual and not expected:
        # A signature queued before the switch is not a claim on the current episode.
        raise Stale()
    if manual and command and command.selection:
        records = decision_store.locked(conn, [command.selection[0].key])
    elif expected:
        records = [expected]
    else:
        records = [r for r in decision_store.load(conn).values() if r.signature == signature]
    if len(records) != 1:
        raise Stale()
    record = records[0]
    if not manual and action != "summary" and (record.step.owner, record.step.claim) != ("muxxy", action):
        raise Stale()
    if action != "summary" and not config:
        config = settings.current()
    permit = Permit(signature, action, record, config, run_id=generation.run_id, manual=manual)
    permit.require(conn)
    return permit


def obtain(signature: str, action: str, *, manual: bool = False) -> Permit:
    with db.session() as conn:
        return claim(conn, signature, action, manual=manual)


def _check(permit: Permit | None, key: str) -> None:
    with db.session() as conn:
        if not permit:
            if not replay_guard.unguarded(decision_store.generation(conn)):
                raise Stale()
            return
        if key.startswith(PREFIX) and (key.split(":part ", 1)[0] != permit.filing_key or permit.action != "file"):
            raise Stale()
        permit.require(conn)


async def before(key: str = "", *, permit: Permit | None = None) -> None:
    """A health draft outside its authorized filing cannot spend or write in the new generation."""
    permit = permit or active()
    if permit or key.startswith(PREFIX):
        await asyncio.to_thread(_check, permit, key)


def attach(conn: psycopg.Connection, key: str, ref: str) -> None:
    """Save every verified result, including a split part, before the first move or assignment."""
    from meta_harness.health import dispatch

    permit = active()
    if permit and permit.legacy_link:
        dispatch.attach_issue(conn, permit.legacy_link, ref)
    elif permit and permit.record:
        record = permit.record
        if decision_store.generation(conn, lock=True).live != GENERATION:
            raise Stale()
        receipt = conn.execute(
            "UPDATE planner.health_tracker_step SET state='done', finished_at=clock_timestamp() "
            "WHERE generation=%s AND scoped_key=%s AND episode=%s AND target=%s AND step='create' "
            "AND state='pending' RETURNING revision",
            (GENERATION, record.key, record.episode, key),
        ).fetchone()
        if not receipt:
            raise Stale()
        # A lost response may be recovered by the original filing mark on a later revision.
        dispatch.attach_issue(conn, replace(record, revision=receipt[0]), ref)


def repair_refs(conn: psycopg.Connection, refs: list[str]) -> set[str] | None:
    """Only the decision service can ask a person about an outstanding repair step."""
    if replay_guard.unguarded(decision_store.generation(conn)):
        return None
    rows = conn.execute(
        "SELECT ref FROM planner.health_repair_issue WHERE ref=ANY(%s) "
        "UNION SELECT issue_ref FROM planner.health_problem WHERE issue_ref=ANY(%s)",
        (refs, refs),
    )
    return {ref for (ref,) in rows}


def retry(record: Record, generation: decision_store.Generation, config: settings.Settings) -> Permit:
    """A rollback keeps the original episode as a link, never as the evaluator of a new step."""
    if generation.live == "legacy":
        return Permit(record.signature, "retry", None, config, run_id=generation.run_id, legacy_link=record)
    return Permit(record.signature, "retry", record, config, run_id=generation.run_id)


def for_issue(conn: psycopg.Connection, ref: str, *, health: bool) -> Permit | None:
    """Recover a queued step's identity from its receipt, never from the label or the latest signature."""
    from meta_harness.health import dispatch, repair_inventory

    generation = decision_store.generation(conn, lock=True)
    if replay_guard.unguarded(generation):
        return Permit("", "retry", None) if health else None
    linked = conn.execute("SELECT scoped_key FROM planner.health_repair_issue WHERE ref=%s", (ref,)).fetchone()
    if not linked:
        if repair_inventory.unrelated(conn, ref=ref):
            return None
        if health or conn.execute("SELECT 1 FROM planner.health_problem WHERE issue_ref=%s", (ref,)).fetchone():
            raise Stale()
        return None
    if not dispatch.permitted(conn, ref, now=datetime.now(UTC)):
        raise Stale()
    (record,) = decision_store.locked(conn, [linked[0]])
    permit = retry(record, generation, settings.current())
    permit.require(conn)
    return permit


def retries(step: str) -> list[str]:
    """A refused assignment needs a retry even when the tracker moved the issue successfully."""
    with db.session() as conn:
        if decision_store.generation(conn).live != GENERATION:
            return []
        return [
            ref
            for (ref,) in conn.execute(
                "SELECT target FROM planner.health_tracker_step s JOIN planner.health_repair_issue i "
                "ON (s.generation,s.scoped_key,s.episode,s.target)=(i.generation,i.scoped_key,i.episode,i.ref) "
                "WHERE s.generation=%s AND s.state='failed' AND s.step=%s",
                (GENERATION, step),
            )
        ]


def retry_label(permit: Permit, ref: str) -> Permit | None:
    """Carry the same decision across the tracker read, only for a refused Send on this issue."""
    if not permit.record:
        return None
    with db.session() as conn:
        failed = conn.execute(
            "SELECT 1 FROM planner.health_tracker_step WHERE generation=%s AND scoped_key=%s AND episode=%s "
            "AND target=%s AND step='label' AND state='failed'",
            (GENERATION, permit.record.key, permit.record.episode, ref),
        ).fetchone()
        if not failed:
            return None
        permit.require(conn)
        return for_issue(conn, ref, health=True)


def _step(permit: Permit, step: str) -> str:
    """A later deployed fix can need its own close or reopen within the same episode."""
    if permit.verification:
        return f"{step}:{permit.verification['fix_sha']}:{permit.verification['deployed_at']}"
    return step


@dataclass(frozen=True)
class Pending:
    """The exact request to look up. It confers no permission to write to the tracker."""

    scoped_key: str
    episode: UUID
    target: str
    step: str
    started_at: datetime
    lookup: dict[str, str]
    overdue: bool

    @property
    def warning(self) -> str:
        what = self.step.partition(":")[0]
        return f"Muxxy cannot confirm the {what} request for {self.target}. Check the tracker before making another change."


def pending() -> list[Pending]:
    """Check lost replies even after expiry. Rotate through older requests if a tracker stays down."""
    from meta_harness.health import dispatch

    with db.session() as conn, conn.cursor(row_factory=class_row(Pending)) as cur:
        if decision_store.generation(conn).live != GENERATION:
            return []
        return cur.execute(
            "SELECT scoped_key, episode, target, step, started_at, COALESCE(lookup, '{}') AS lookup, "
            "started_at <= clock_timestamp() - %s AS overdue FROM planner.health_tracker_step "
            "WHERE generation=%s AND state='pending' ORDER BY checked_at NULLS FIRST, started_at LIMIT 50",
            (dispatch.OVERDUE, GENERATION),
        ).fetchall()


def waiting(conn: psycopg.Connection) -> set[str]:
    """A pending write is neither a refusal nor permission to skip a step after the refusal limit."""
    if decision_store.generation(conn).live != GENERATION:
        return set()
    rows = conn.execute(
        "SELECT target FROM planner.health_tracker_step WHERE generation=%s AND state='pending'", (GENERATION,)
    )
    return {target for (target,) in rows}


def recover_create(request: Pending, ref: str) -> None:
    """Use the builder's receipt transaction, never the authority of a later episode or policy."""
    from meta_harness.planner import filings

    with db.session() as conn:
        records = decision_store.locked(conn, [request.scoped_key])
    if (
        not records
        or records[0].episode != request.episode
        or str(records[0].decision.version) != request.lookup["version"]
    ):
        raise Stale()
    with working(Permit(request.lookup["signature"], "receipt", records[0])):
        filings._filed(request.target, ref)


def checked(request: Pending, confirmed: bool) -> bool:
    """A late lookup never claims a later attempt or undoes a reply. Return whether to flag an overdue step."""
    identity = (GENERATION, request.scoped_key, request.episode, request.target, request.step)
    with db.session() as conn:
        row = conn.execute(
            "UPDATE planner.health_tracker_step SET checked_at=clock_timestamp(), "
            "state=CASE WHEN %s THEN 'done' ELSE state END, "
            "finished_at=CASE WHEN %s THEN clock_timestamp() ELSE NULL END "
            "WHERE generation=%s AND scoped_key=%s AND episode=%s AND target=%s AND step=%s "
            "AND started_at=%s AND state='pending' RETURNING warned_at",
            (confirmed, confirmed, *identity, request.started_at),
        ).fetchone()
        if not row:
            return False
        if confirmed and (request.step == "label" or request.step.startswith("unlabel:")):
            conn.execute(
                "UPDATE planner.health_problem SET issue_labeled=%s WHERE signature=%s AND issue_ref=%s",
                (request.step == "label", request.lookup.get("signature"), request.target),
            )
        warn = request.overdue and not confirmed and row[0] is None
        if warn:
            # Keep checking the tracker. The same lost reply must not create a new failure on each pass.
            conn.execute(
                "UPDATE planner.health_tracker_step SET warned_at=clock_timestamp() "
                "WHERE generation=%s AND scoped_key=%s AND episode=%s AND target=%s AND step=%s",
                identity,
            )
        if confirmed or warn:
            # Show the hold without counting it as a refusal. A refusal limit must never bypass uncertainty.
            conn.execute(
                "UPDATE planner.health_problem SET fix_error=%s WHERE signature=%s AND issue_ref=%s "
                "AND fix_error IS NOT DISTINCT FROM %s",
                (
                    None if confirmed else request.warning,
                    request.lookup.get("signature"),
                    request.target,
                    request.warning if confirmed else None,
                ),
            )
        return warn


def _rollback_step(conn: psycopg.Connection, permit: Permit, target: str, step: str) -> None:
    """The legacy issue builder keeps its own receipts. Check what this permit may write before it does."""
    from meta_harness.health import store

    selected = permit.rollback
    if not selected or permit.action == "summary":
        raise Stale()
    if permit.action == "file":
        if step == "create" and target.split(":part ", 1)[0] != permit.filing_key:
            raise Stale()
        if step == "ensure-label" and (not permit.config or target != permit.config.repo):
            raise Stale()
        if step == "create" and not permit.manual:
            check = store.checked(store._row(conn, permit.signature))
            if not check or check["verdict"] != rules.BUG:
                raise Stale()
        return
    if target != selected.issue or step in ("create", "ensure-label", "move", "assign", "goal-assign"):
        raise Stale()
    if step == "label" and not store.labeled(store._row(conn, permit.signature)):
        raise Stale()
    if step.startswith("return:"):
        left = selected.choices["plan_left_out"]
        if permit.action != "send" or not left or step != f"return:{left.get('goal_id')}:0":
            raise Stale()


def _reserve(permit: Permit, target: str, step: str, marker: str = "") -> bool:
    from meta_harness.health import store

    if permit.action == "wait" or (
        permit.action == "verify" and step != f"verification:{DONE}" and not step.startswith("comment:")
    ):
        raise Stale()
    with db.session() as conn:
        permit.require(conn)
        record = permit.record or (permit.legacy_link if permit.action == "retry" else None)
        if not record:
            if permit.run_id:
                _rollback_step(conn, permit, target, step)
            return True
        if step in ("move", "assign", "goal-assign"):
            if (
                permit.action not in ("file", "retry")
                or not conn.execute(
                    "SELECT 1 FROM planner.health_repair_issue WHERE generation=%s AND scoped_key=%s "
                    "AND episode=%s AND ref=%s",
                    (GENERATION, record.key, record.episode, target),
                ).fetchone()
            ):
                raise Stale()
        elif step in ("create", "ensure-label"):
            if permit.action not in ("file", "retry"):
                raise Stale()
        elif target != record.issue or permit.action in ("assess", "summary", "file"):
            raise Stale()
        elif step == "label":
            if permit.action not in ("send", "retry") or not store.labeled(store._row(conn, permit.signature)):
                raise Stale()
        elif step.startswith("return:"):
            left = store._row(conn, permit.signature).get("plan_left_out") or {}
            if permit.action != "send" or step != f"return:{left.get('goal_id')}:{record.revision}":
                raise Stale()
        elif step == "unlabel" and permit.action != "regress":
            raise Stale()
        if not permit.record:
            # Rollback retries use the same repair links but keep the legacy builder's receipts.
            return True
        # A different comment body, revision or deployment cannot bypass an unanswered request.
        # Returning an issue holds its own reservation across its nested pick-up move.
        if (
            step != "ensure-label"
            and conn.execute(
                "SELECT 1 FROM planner.health_tracker_step WHERE generation=%s AND target=%s AND state='pending' "
                "AND NOT (%s AND scoped_key=%s AND episode=%s AND revision=%s AND step LIKE 'return:%%')",
                (GENERATION, target, step == "return-move", record.key, record.episode, record.revision),
            ).fetchone()
        ):
            raise Stale()
        if permit.verification and step.startswith("comment:"):
            # A deployment gets one comment per outcome, even when the counts in the text change.
            suffix = _step(permit, "")
            if conn.execute(
                "SELECT 1 FROM planner.health_tracker_step WHERE generation=%s AND scoped_key=%s AND episode=%s "
                "AND target=%s AND action=%s AND state='done' AND starts_with(step,'comment:') AND right(step,%s)=%s",
                (GENERATION, record.key, record.episode, target, permit.action, len(suffix), suffix),
            ).fetchone():
                return False
        lookup = {"signature": permit.signature}
        if marker:
            lookup["marker"] = marker
        if permit.config and step in ("assign", "goal-assign"):
            lookup["assignee"] = permit.config.assignee
        if permit.config and step in ("ensure-label", "create"):
            lookup.update(
                tracker=permit.config.tracker,
                project=permit.config.project,
                repo=permit.config.repo,
                version=str(record.decision.version),
            )
        step = _step(permit, step)
        key = (GENERATION, record.key, record.episode, target, step)
        started = conn.execute(
            "INSERT INTO planner.health_tracker_step AS s "
            "(generation, scoped_key, episode, target, step, revision, action, lookup, state) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'pending') ON CONFLICT (generation, scoped_key, episode, target, step) "
            "DO UPDATE SET state='pending', revision=EXCLUDED.revision, action=EXCLUDED.action, "
            "lookup=EXCLUDED.lookup, checked_at=NULL, warned_at=NULL, started_at=clock_timestamp(), finished_at=NULL "
            "WHERE s.state='failed' RETURNING step",
            (*key, record.revision, permit.action, Jsonb(lookup)),
        ).fetchone()
        if started:
            return True
        state = conn.execute(
            "SELECT state FROM planner.health_tracker_step WHERE generation=%s AND scoped_key=%s "
            "AND episode=%s AND target=%s AND step=%s",
            key,
        ).fetchone()
        if not state or state[0] != "done":
            raise Stale()
        return False


def _finish(record: Record, target: str, step: str, done: bool) -> None:
    with db.session() as conn:
        conn.execute(
            "UPDATE planner.health_tracker_step SET state=%s, finished_at=clock_timestamp() "
            "WHERE generation=%s AND scoped_key=%s AND episode=%s AND target=%s AND step=%s AND state='pending'",
            ("done" if done else "failed", GENERATION, record.key, record.episode, target, step),
        )


async def start(target: str, step: str, *, marker: str = "") -> bool:
    """False means this exact step already succeeded. A pending reply never grants a second try."""
    permit = active()
    return not permit or await asyncio.to_thread(_reserve, permit, target, step, marker)


async def finish(target: str, step: str, *, done: bool = True) -> None:
    if (permit := active()) and permit.record:
        await asyncio.to_thread(_finish, permit.record, target, _step(permit, step), done)
