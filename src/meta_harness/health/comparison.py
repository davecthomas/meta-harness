"""Observe both Health readers on the same pass. Only the trial audit changes here."""

from collections import Counter
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from typing import TYPE_CHECKING, Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from meta_harness.health import causes, decision_store, impact_feed, policy, presentation, rules
from meta_harness.health.decisions import GENERATION, STALL, Record
from meta_harness.planner import actions

if TYPE_CHECKING:
    from meta_harness.health.service import Inputs

DAY = timedelta(days=1)
HORIZONS = {f"{hours}h": timedelta(hours=hours) for hours in (1, 6, 24)}


def _id(value: str) -> str:
    """Correlate asks, blocks and scopes without retaining paths, task IDs or settings."""
    return sha256(value.encode()).hexdigest()[:32]


def _asks(rows: list[dict], mode: str) -> list[str]:
    """Count what Needs you would actually show, including its grouping and suppression."""
    return sorted(f"{ask['action']}:{_id(ask['signature'])}" for ask in actions.for_health(rows, mode))


def _readers(inputs: "Inputs", records: dict[str, Record], mode: str) -> dict[str, Any]:
    """Compare individual human actions as well as the two grouped lists. A card alone isn't a need."""
    current = {}
    for signature, row in inputs.rows.items():
        action = policy.action(row, mode)
        if action:
            current[signature] = action if isinstance(action, str) else action.id
    attention = [dict(inputs.rows[s], attention=True) for s in current]
    proposed = []
    differences = []
    matched = set()
    for item in records.values():
        old = current.get(item.signature)
        new = item.step.action if item.step.owner == "person" else None
        if new:
            members = [records[key] for key in item.members] or [item]
            proposed.append(presentation.project(item, members, inputs.rows.get(item.signature)))
        matched.add(item.signature)
        if old != new:
            differences.append(
                dict(
                    scope=_id(item.key),
                    signature=_id(item.signature) if item.signature else None,
                    episode=str(item.episode),
                    signal=item.kind,
                    service=item.source,
                    version=item.decision.version,
                    reason=item.decision.reason,
                    step_reason=item.step.reason,
                    current=old,
                    proposed=new,
                )
            )
    # A removed ask can have no decision at all. Don't drop it in a join to the new generation.
    for signature in current.keys() - matched:
        row = inputs.rows[signature]
        differences.append(
            dict(
                scope=_id(signature),
                signal=row.get("kind"),
                service=row.get("service"),
                version=None,
                reason="no_decision",
                current=current[signature],
                proposed=None,
            )
        )
    return {
        "current_attention": len(causes.grouped(attention)),
        "proposed_attention": len(causes.grouped(proposed)),
        "current": _asks(list(inputs.rows.values()), mode),
        "proposed": _asks(proposed, mode),
        "differences": sorted(differences, key=lambda d: d["scope"]),
    }


def _blocks(conn: psycopg.Connection, records: dict[str, Record], now: datetime) -> dict[str, Any] | None:
    """Check the independent task snapshot, including blocks missing from the decision inputs."""
    at, facts = decision_store.owner(conn, impact_feed.SOURCE, now)
    if not at:
        return None
    blocks = {}
    for block in impact_feed.BLOCKS.validate_python(facts):
        item = records.get(block.key)
        detected = bool(
            item
            and item.decision.status == "active"
            and item.decision.priority in ("high", "critical")
            and block.task_id in item.blocked
        )
        started = block.blocked_at.astimezone(UTC).isoformat()
        identity = _id(f"{block.task_id}:{block.attempt}:{started}")
        blocks[identity] = {"at": started, "detected": detected}
    return blocks


def _next_failed(conn: psycopg.Connection, item: Record, expired: datetime, now: datetime) -> bool | None:
    """A single failed run may only start Watching. Check the first actual run, not its priority."""
    row = conn.execute(
        "SELECT passed, ended_at, missed FROM planner.health_check_run WHERE service = %s AND name = %s "
        "AND started_at > %s AND started_at <= %s ORDER BY started_at, id LIMIT 1",
        (item.source, item.key.split(":", 2)[-1], expired, now),
    ).fetchone()
    return not row[0] if row and row[0] is not None and row[1] and row[1] <= now and row[2] == 0 else None


def _edge_failure(settled: policy.RouteEvidence, expired: datetime) -> bool:
    """Use the occurrence time rather than crediting or discarding a whole boundary minute."""
    return any(
        at and expired < at <= expired + DAY and at < settled.end
        for minute in settled.minutes
        if minute.slow or minute.failures
        for at in (minute.first_slow, minute.last_slow, minute.last_failure)
    )


def _follow(
    conn: psycopg.Connection, inputs: "Inputs", records: dict[str, Record], now: datetime, continuous: bool
) -> None:
    """Count a new episode by observation time, but wait for settled evidence through each horizon."""
    if not continuous:
        conn.execute(
            "UPDATE planner.health_followup SET finished=true WHERE generation = %s AND NOT finished", (GENERATION,)
        )
        return
    with conn.cursor(row_factory=dict_row) as cur:
        pending = cur.execute(
            "SELECT * FROM planner.health_followup WHERE generation = %s AND NOT finished", (GENERATION,)
        ).fetchall()
    if not pending:
        return
    by_scope = {_id(item.key): item for item in records.values()}
    updates = []
    for case in pending:
        item = by_scope.get(case["scope"])
        expired = case["expired_at"]
        through = case["through_at"]
        returned, failed, edge = case["returned_at"], case["next_failed"], case["edge_failure"]
        end = None
        if item and item.decision.version == case["version"] and item.kind == case["kind"]:
            if item.kind == "latency":
                pair = inputs.routes.get(item.key.removeprefix("GET "))
                if pair and pair[1].settled and pair[1].since <= through and now < pair[1].valid_until:
                    settled = pair[1]
                    end = settled.end
                    if end >= expired + DAY:
                        edge = _edge_failure(settled, expired)
            elif signal := inputs.signals.get(item.key):
                evidence = signal.evidence
                # A fresh deadline alone does not bridge a hole in a continuous report feed.
                covered = item.kind not in rules.KINDS or evidence.since <= through
                if covered and now < evidence.valid_until and not evidence.missed:
                    end = evidence.end
                    if item.kind == "scheduled" and failed is None and (evidence.checked_at or expired) > expired:
                        failed = _next_failed(conn, item, expired, now)
            if item.episode != case["episode"] and not returned:
                returned = now
        if end:
            through = max(through, min(now, end, expired + DAY))
        finished = not end or (through >= expired + DAY and (case["kind"] != "scheduled" or failed is not None))
        if (
            finished
            or through != case["through_at"]
            or returned != case["returned_at"]
            or failed != case["next_failed"]
        ):
            updates.append((through, returned, failed, edge, finished, case["episode"]))
    if updates:
        with conn.cursor() as cur:
            cur.executemany(
                "UPDATE planner.health_followup SET through_at=%s, returned_at=%s, next_failed=%s, "
                "edge_failure=%s, finished=%s WHERE episode=%s",
                updates,
            )


def observe(
    conn: psycopg.Connection,
    inputs: "Inputs",
    records: list[Record],
    previous: dict[str, Record],
    now: datetime,
    complete: bool,
    *,
    mode: str | None = None,
) -> None:
    """Record a pass under the caller's generation lock. A replay cannot extend an interval twice."""
    last = conn.execute(
        "SELECT started_at, sampled_at, complete, facts FROM planner.health_comparison "
        "WHERE generation=%s ORDER BY started_at DESC LIMIT 1",
        (GENERATION,),
    ).fetchone()
    if last and last[1] >= now:
        return
    if mode is None:
        # Use only this pass's saved replay inputs. Never reread a possibly newer configuration.
        saved = conn.execute(
            "SELECT inputs->>'filing' FROM planner.health_decision WHERE generation=%s AND evaluated_at=%s LIMIT 1",
            (GENERATION, now),
        ).fetchone()
        mode = saved[0] if saved else None
    current = {r.key: r for r in records}
    facts = _readers(inputs, current, mode) if mode else {}
    facts["blocks"] = _blocks(conn, current, now)
    nearby = last if last and now - last[1] < STALL else None
    if (
        nearby
        and nearby[2] == complete
        and nearby[3] == facts
        and now.astimezone(UTC).date() == nearby[0].astimezone(UTC).date()
    ):
        conn.execute(
            "UPDATE planner.health_comparison SET sampled_at=%s WHERE generation=%s AND started_at=%s",
            (now, GENERATION, nearby[0]),
        )
    else:
        conn.execute(
            "INSERT INTO planner.health_comparison (generation,started_at,sampled_at,complete,facts) "
            "VALUES (%s,%s,%s,%s,%s)",
            (GENERATION, now, now, complete, Jsonb(facts)),
        )
    _follow(conn, inputs, current, now, bool(nearby and nearby[2] and complete))
    if complete:
        for item in records:
            prior = previous.get(item.key)
            if item.decision.status == "expired" and prior and prior.decision.status in ("active", "watching"):
                conn.execute(
                    "INSERT INTO planner.health_followup (episode,generation,scope,version,kind,expired_at,through_at) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                    (item.episode, GENERATION, _id(item.key), item.decision.version, item.kind, now, now),
                )
    keep = now - 30 * DAY
    conn.execute("DELETE FROM planner.health_comparison WHERE sampled_at < %s", (keep,))
    conn.execute("DELETE FROM planner.health_followup WHERE expired_at < %s", (keep,))


def _returns(conn: psycopg.Connection) -> dict[str, dict[str, int]]:
    """A positive return needs the full follow-up too. Recurrence doesn't prove the expiry was wrong."""
    rows = conn.execute(
        "SELECT through_at-expired_at, returned_at-expired_at, next_failed, kind, edge_failure "
        "FROM planner.health_followup WHERE generation=%s",
        (GENERATION,),
    ).fetchall()
    results = {}
    for name, limit in HORIZONS.items():
        eligible = [delay for elapsed, delay, *_ in rows if elapsed >= limit]
        results[name] = {
            "complete": len(eligible),
            "returned": sum(delay is not None and delay <= limit for delay in eligible),
        }
    next_runs = [failed for _, _, failed, _, _ in rows if failed is not None]
    routes = [edge for elapsed, _, _, kind, edge in rows if kind == "latency" and elapsed >= DAY]
    results["next_run"] = {"complete": len(next_runs), "failed": sum(next_runs)}
    results["edge_24h"] = {"complete": len(routes), "slow_or_failed": sum(routes)}
    return results


def _day(daily: dict[date, dict], at: datetime) -> dict[str, Any]:
    return daily.setdefault(
        at.date(),
        {"detected_after_seconds": [], "missed": set(), "differences": [], "removed": set(), "complete_seconds": 0},
    )


def _wait(day: dict[str, Any], facts: dict[str, Any], seconds: float) -> None:
    day["complete_seconds"] += seconds
    for side in ("current", "proposed"):
        if side in facts:
            wait = f"{side}_wait_seconds"
            day[wait] = day.get(wait, 0) + seconds * len(facts[side])


def report(conn: psycopg.Connection) -> dict[str, Any]:
    """Read the retained comparison. Daily attention is the last sample; waits are observed ask-seconds.

    Count distinct requests and blockers per UTC day. Neither a stalled pass nor incomplete inputs
    supply waiting time. No input here attests to who acted or what else they could have done.
    """
    with conn.cursor(row_factory=dict_row) as cur:
        spans = cur.execute(
            "SELECT started_at, sampled_at, complete, facts, lead(started_at) OVER w AS following, "
            "lead(complete) OVER w AS next_complete FROM planner.health_comparison WHERE generation=%s "
            "WINDOW w AS (ORDER BY started_at) ORDER BY started_at",
            (GENERATION,),
        ).fetchall()
    daily = {}
    detected = set()
    for span in spans:
        start, end = span["started_at"].astimezone(UTC), span["sampled_at"]
        facts = span["facts"]
        day = _day(daily, start)
        if span["complete"] and span["next_complete"] and span["following"] - end < STALL:
            end = span["following"]
        midnight = start.replace(hour=0, minute=0, second=0, microsecond=0) + DAY
        if end > midnight:
            _wait(_day(daily, midnight), facts, (end - midnight).total_seconds())
            end = midnight
        _wait(day, facts, (end - start).total_seconds() if span["complete"] else 0)
        if "current" in facts:
            day["removed"].update(set(facts["current"]) - set(facts["proposed"]))
        for side in ("current", "proposed"):
            day[f"{side}_attention"] = facts.get(f"{side}_attention")
            if side not in facts:
                day["missing_mode"] = True
                continue
            asks = facts[side]
            day.setdefault(side, set()).update(asks)
            day.setdefault(f"{side}_duplicates", set()).update(k for k, n in Counter(asks).items() if n > 1)
        for change in facts.get("differences", []):
            if change not in day["differences"]:
                day["differences"].append(change)
        if facts["blocks"] is None:
            day["missing_owner"] = True
        else:
            day["owner_observed"] = True
        for identity, block in (facts["blocks"] or {}).items():
            if not block["detected"]:
                day["missed"].add(identity)
            elif identity not in detected:
                detected.add(identity)
                day["detected_after_seconds"].append((start - datetime.fromisoformat(block["at"])).total_seconds())
    for day in daily.values():
        missed = day.pop("missed")
        day["missed_blockers"] = len(missed) if day.pop("owner_observed", False) else None
        removed = day.pop("removed")
        day["removed_asks"] = len(removed) if "current" in day else None
        for side in ("current", "proposed"):
            day[f"{side}_asks"] = len(day.pop(side)) if side in day else None
            duplicates = f"{side}_duplicates"
            day[duplicates] = len(day[duplicates]) if duplicates in day else None
    return {
        "daily": daily,
        "audit": spans,
        "returns": _returns(conn),
        "resolved_before_action": None,
        "required_authority": None,
        "avoidable": None,
        "overdue_recovery": None,
    }
