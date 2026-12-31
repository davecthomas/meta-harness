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

import psycopg

from meta_harness import db, errors
from meta_harness.health import decision_store, decisions, rules, selection, settings
from meta_harness.health.decisions import GENERATION, Record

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

    @property
    def filing_key(self) -> str:
        """Do not reuse a previous episode's paid preparation or unfinished split."""
        suffix = f":{self.record.episode}" if self.record else ""
        return f"{PREFIX}{self.signature}{suffix}"

    def matches(self, check: dict[str, Any] | None) -> bool:
        """A signature can outlive its episode and can name more than one scope."""
        if not self.record:
            return True
        return decisions.matches(check, self.record.key, self.record.episode)

    def require(self, conn: psycopg.Connection) -> None:
        """Check the same selection, the live settings and the current holds before a side effect."""
        from meta_harness.health import filing, store

        generation = decision_store.generation(conn, lock=True)
        if not self.record:
            if generation.live != "legacy":
                raise Stale()
            return
        if generation.live != GENERATION:
            raise Stale()
        found = decision_store.locked(conn, [self.record.key])
        if not found or found[0].selection() != self.record.selection() or found[0].revision != self.record.revision:
            raise Stale()
        now = datetime.now(UTC)
        current = found[0].current(now, generation.completed_at)
        if self.verification is not None:
            from meta_harness.health import fix_feed

            if (
                self.action not in ("verify", "regress")
                or self.verification.get("signature") != current.signature
                or self.verification.get("issue_ref") != current.issue
                or fix_feed.gate(conn, self.verification, now) != self.action
            ):
                raise Stale()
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
        if self.action == "send":
            if not current.issue or row.get("issue_missing_at") or row.get("issue_closed_at") or store.pattern(row):
                raise Stale()
            if (current.step.owner, current.step.action) != ("person", "send"):
                raise Stale()
            if not conn.execute(
                "SELECT 1 FROM planner.health_repair_issue WHERE generation=%s AND scoped_key=%s "
                "AND episode=%s AND ref=%s AND policy_version=%s",
                (GENERATION, current.key, current.episode, current.issue, current.decision.version),
            ).fetchone():
                raise Stale()
            return
        if not store.labeled(row) or row.get("issue_missing_at"):
            raise Stale()
        if self.action == "retry":
            if row.get("issue_closed_at") or current.step.action not in ("file", "follow", "send"):
                raise Stale()
        elif current.step.action != self.action:
            raise Stale()
        if self.action in ("assess", "file"):
            if row["state"] != rules.SUGGESTED or row["goal_id"] or row["last_seen"] < filing._deployed(conn, now):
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
    with db.session() as conn:
        return decision_store.generation(conn).live == "legacy"


def claim(
    conn: psycopg.Connection,
    signature: str,
    action: str,
    *,
    manual: bool = False,
    config: settings.Settings | None = None,
    expected: Record | None = None,
) -> Permit:
    """Lock the exact manual selection or an unambiguous service decision. Never resolve an alias."""
    generation = decision_store.generation(conn, lock=True)
    command = _selected.get()
    if manual:
        try:
            selection.require(conn, signature, command, action, now=datetime.now(UTC))
        except errors.NotNow as err:
            raise Stale() from err
    if generation.live == "legacy" and not expected:
        return Permit(signature, action, None)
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
    if not manual and action != "summary" and (record.step.owner, record.step.action) != ("muxxy", action):
        raise Stale()
    if action != "summary" and not config:
        config = settings.current()
    permit = Permit(signature, action, record, config)
    permit.require(conn)
    return permit


def obtain(signature: str, action: str, *, manual: bool = False) -> Permit:
    with db.session() as conn:
        return claim(conn, signature, action, manual=manual)


def _check(permit: Permit | None, key: str) -> None:
    with db.session() as conn:
        if not permit:
            if decision_store.generation(conn).live != "legacy":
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

    if (permit := active()) and permit.record:
        record = permit.record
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
    if decision_store.generation(conn).live == "legacy":
        return None
    rows = conn.execute(
        "SELECT ref FROM planner.health_repair_issue WHERE ref=ANY(%s) "
        "UNION SELECT issue_ref FROM planner.health_problem WHERE issue_ref=ANY(%s)",
        (refs, refs),
    )
    return {ref for (ref,) in rows}


def for_issue(conn: psycopg.Connection, ref: str, *, health: bool) -> Permit | None:
    """Recover a queued step's identity from its receipt, never from the label or the latest signature."""
    from meta_harness.health import dispatch

    generation = decision_store.generation(conn, lock=True)
    if generation.live == "legacy":
        return Permit("", "retry", None) if health else None
    linked = conn.execute("SELECT scoped_key FROM planner.health_repair_issue WHERE ref=%s", (ref,)).fetchone()
    if not linked:
        if health or conn.execute("SELECT 1 FROM planner.health_problem WHERE issue_ref=%s", (ref,)).fetchone():
            raise Stale()
        return None
    if generation.live != GENERATION or not dispatch.permitted(conn, ref, now=datetime.now(UTC)):
        raise Stale()
    (record,) = decision_store.locked(conn, [linked[0]])
    permit = Permit(record.signature, "retry", record, settings.current())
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


def _reserve(permit: Permit, target: str, step: str) -> bool:
    from meta_harness.health import store

    with db.session() as conn:
        permit.require(conn)
        record = permit.record
        if not record:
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
        step = _step(permit, step)
        key = (GENERATION, record.key, record.episode, target, step)
        started = conn.execute(
            "INSERT INTO planner.health_tracker_step AS s "
            "(generation, scoped_key, episode, target, step, revision, action, state) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,'pending') ON CONFLICT (generation, scoped_key, episode, target, step) "
            "DO UPDATE SET state='pending', revision=EXCLUDED.revision, action=EXCLUDED.action, "
            "started_at=clock_timestamp(), finished_at=NULL WHERE s.state='failed' RETURNING step",
            (*key, record.revision, permit.action),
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
            "WHERE generation=%s AND scoped_key=%s AND episode=%s AND target=%s AND step=%s",
            ("done" if done else "failed", GENERATION, record.key, record.episode, target, step),
        )


async def start(target: str, step: str) -> bool:
    """False means this exact step already succeeded. A pending reply never grants a second try."""
    permit = active()
    return not permit or await asyncio.to_thread(_reserve, permit, target, step)


async def finish(target: str, step: str, *, done: bool = True) -> None:
    if (permit := active()) and permit.record:
        await asyncio.to_thread(_finish, permit.record, target, _step(permit, step), done)
