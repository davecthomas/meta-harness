"""Evidence for the requests the live Needs you list made during the Health trial.

Each comparison span keeps the permission and the members of each request as seen
then. Outcomes belong to episodes, not to a signature or to the latest list.
"""

from collections import Counter, defaultdict
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

from meta_harness.health import decision_store, decisions, policy, reading, replay_guard, rules, store
from meta_harness.health.decisions import GENERATION, Record

if TYPE_CHECKING:
    from meta_harness.health.service import Inputs

_FIRST_CHECK = decisions.Step("muxxy", "assess", "new_episode")


def digest(value: str) -> str:
    """Correlate observations without retaining a route, setting, issue or user ID."""
    return sha256(value.encode()).hexdigest()[:32]


def identity(ask: dict[str, Any]) -> str:
    return f"{ask['action']}:{digest(ask['signature'])}"


def _legacy_bug(check: dict, opened: datetime, through: datetime) -> bool:
    """Only a check made during this episode can explain an unversioned filing."""
    if (
        not isinstance(check, dict)
        or check.get("verdict") != rules.BUG
        or check.keys() & {"generation", "key", "episode"}
    ):
        return False
    at = reading.at({"time_utc": check.get("at")})
    return at is not None and opened <= at <= through


def _after_check(item: Record, row: dict, mode: str, at: datetime, check: dict) -> decisions.Step:
    """Replay only the assessment the trial already chose. Never change the saved record or verdict."""
    return decisions._next(
        item.kind, item.decision, row, mode, item.opened_at, at, not item.blocked, item.fix_at, check
    )


def observed(conn: psycopg.Connection, inputs: "Inputs", records: dict[str, Record], mode: str) -> dict[str, Record]:
    """Show the first trial what a legacy check found, without giving a command that check."""
    if not replay_guard.unguarded(decision_store.generation(conn)):
        return records
    counts = Counter(item.signature for item in records.values())
    result = records.copy()
    for key, item in records.items():
        if item.ambiguous or counts[item.signature] != 1 or item.step != _FIRST_CHECK:
            continue
        row = inputs.rows.get(item.signature, {})
        check = row.get("check") or {}
        if _legacy_bug(check, item.opened_at, item.evaluated_at):
            result[key] = replace(item, step=_after_check(item, row, mode, item.evaluated_at, check))
    return result


def _member(item: Record, row: dict[str, Any], mode: str) -> dict[str, Any]:
    """Record the decision, not the log, tracker response or text of a hold."""
    check = row.get("check") or {}
    current = decisions.matches(check, item.key, item.episode) and check.get("generation") == GENERATION
    return {
        "episode": str(item.episode),
        "scope": digest(item.key),
        "signature": digest(item.signature),
        "version": item.decision.version,
        "revision": item.revision,
        "status": item.decision.status,
        "owner": item.step.owner,
        "step": item.step.action,
        "reason": item.step.reason,
        "blocked": bool(item.blocked),
        "held": bool(row.get("held") or row.get("pattern") or item.dismissed),
        "permission": digest(item.fix_at) if item.fix_at else None,
        "confirmed_bug": bool(current and check.get("verdict") == rules.BUG)
        or (item.step.action == "file" and _legacy_bug(check, item.opened_at, item.evaluated_at)),
        "filing_error": bool(row.get("filing_error")),
        "fix_error": bool(row.get("fix_error")),
        "automatic": mode == "automatic" and item.step.owner == "muxxy" and item.step.action == "file",
    }


def requests(
    live: list[dict],
    trial: list[dict],
    choices: list[tuple[dict, policy.Action | None]],
    records: dict[str, Record],
    mode: str,
) -> list[dict]:
    """Keep one audit per grouped request, including a member with no matching decision."""
    from meta_harness.planner import actions

    if not live:
        return []
    groups: dict[str, list[dict]] = defaultdict(list)
    systems: dict[str, list[dict]] = defaultdict(list)
    for row, action in choices:
        if action is None or action == "card":
            continue
        if action in ("file", "send"):
            # The actual Needs you list already excluded duplicate reports.
            groups[row["signature"]].append(row)
            continue
        if actions._said_by_another(row, action, choices):
            continue
        if not isinstance(action, str):
            systems[action.id].append(row)
        else:
            groups["health:high"].append(row)
    for rows in systems.values():
        groups["health:" + min(r["signature"] for r in rows)] = rows
    by_signature: dict[str, list[Record]] = defaultdict(list)
    for item in records.values():
        by_signature[item.signature].append(item)
    approvals = {
        (identity(ask), ask["selection"][0]["episode"])
        for ask in trial
        if ask["action"] in ("file_health_issue", actions.SEND_TO_SELF_HEALING) and len(ask["selection"]) == 1
    }
    results = []
    for ask in live:
        members = []
        missing = []
        for row in sorted(groups[ask["signature"]], key=lambda r: r["signature"]):
            matches = by_signature[row["signature"]]
            if len(matches) != 1 or matches[0].ambiguous or matches[0].decision.status == "unknown":
                missing.append(digest(row["signature"]))
                continue
            members.append(_member(matches[0], row, mode))
        key = identity(ask)
        results.append(
            dict(
                ask=key,
                mode=mode,
                members=members,
                missing=missing,
                authority=len(members) == 1
                and members[0]["confirmed_bug"]
                and (key, members[0]["episode"]) in approvals,
            )
        )
    return sorted(results, key=lambda r: r["ask"])


def acted(conn: psycopg.Connection, signature: str, action: str, at: datetime | None = None) -> None:
    """Record the first accepted operator command, even if its external step later fails."""
    at = at or datetime.now(UTC)
    conn.execute(
        "UPDATE planner.health_ask_audit SET acted_at=%s, human_action=%s "
        "WHERE generation=%s AND signature_hash=%s AND expired_at IS NULL "
        "AND asked_at <= %s AND (acted_at IS NULL OR acted_at > %s)",
        (at, action, GENERATION, digest(signature), at, at),
    )


def _permission(conn: psycopg.Connection, item: Record, mode: str, claimed: datetime, automatic: bool) -> bool | None:
    """Compare a claim to its own decision. None means the filing still owes a new code check."""
    if item.dismissed or item.decision.status != "active" or not item.evaluated_at <= claimed < item.valid_until:
        return False
    owner = "muxxy" if automatic else "person"
    if item.step.action == "file":
        return item.step.owner == owner
    if item.step != _FIRST_CHECK:
        return False
    # Legacy filing can check the code and file in a single attempt. Keep a
    # conditional result only when the policy would allow filing after a bug.
    row = store.one(conn, item.signature, claimed)
    check = row.get("check") or {}
    confirmed = _legacy_bug(check, item.opened_at, claimed)
    candidate = check if confirmed else {"verdict": rules.BUG, "at": claimed.isoformat()}
    step = _after_check(item, row, mode, claimed, candidate)
    if (step.owner, step.action) != (owner, "file"):
        return False
    return True if confirmed else None


def filing_claim(conn: psycopg.Connection, signature: str, claimed: datetime, *, automatic: bool) -> None:
    """Keep even an unmatched claim: a completed write without an episode must block the switch."""
    rows = conn.execute(
        "SELECT record, inputs->>'filing' FROM planner.health_decision WHERE generation=%s AND record->>'signature'=%s",
        (GENERATION, signature),
    ).fetchall()
    # A nil UUID cannot match an episode, which is always a version 5 UUID.
    episode, permitted = UUID(int=0), False
    if len(rows) == 1:
        record, mode = rows[0]
        item = decision_store._RECORD.validate_python(record)
        if not item.ambiguous and item.opened_at <= claimed:
            episode = item.episode
            permitted = _permission(conn, item, mode, claimed, automatic)
    if not automatic:
        acted(conn, signature, "file", claimed)
    conn.execute(
        "INSERT INTO planner.health_ask_attempt "
        "(generation, episode, signature_hash, action, claimed_at, permitted, manual) "
        "VALUES (%s,%s,%s,'file',%s,%s,%s) ON CONFLICT DO NOTHING",
        (GENERATION, episode, digest(signature), claimed, permitted, not automatic),
    )


def filing_finished(
    conn: psycopg.Connection,
    signature: str,
    claimed: datetime,
    outcome: Literal["filed", "failed", "no_issue", "withdrawn"],
    at: datetime | None = None,
) -> None:
    """A retry or a delayed response cannot change the outcome of another attempt."""
    checked = False
    if outcome == "filed":
        row = conn.execute("SELECT assessment FROM planner.health_problem WHERE signature=%s", (signature,)).fetchone()
        checked = bool(row and _legacy_bug(row[0] or {}, claimed, claimed))
    conn.execute(
        "UPDATE planner.health_ask_attempt SET finished_at=%s, outcome=%s, permitted=COALESCE(permitted,%s) "
        "WHERE generation=%s AND signature_hash=%s AND action='file' AND claimed_at=%s AND outcome IS NULL",
        (at or datetime.now(UTC), outcome, checked, GENERATION, digest(signature), claimed),
    )


def _recovered(inputs: "Inputs", item: Record, now: datetime) -> datetime | None:
    """Use the actual check time, never the time a later pass noticed the expiry."""
    answer = item.decision
    if answer.reason != "recovered" or item.blocked or not answer.reset or answer.reset > now:
        return None
    if item.kind == "latency":
        pair = inputs.routes.get(item.key.removeprefix("GET "))
        if (
            pair
            and pair[1].settled
            and item.settled == answer
            and answer.reset == pair[1].end
            and all(r.available and now < r.valid_until for r in pair)
        ):
            return answer.reset
        return None
    signal = inputs.signals.get(item.key)
    if not signal or signal.source != item.source or signal.evidence.kind != item.kind:
        return None
    check = signal.evidence
    if (
        check.passed is True
        and check.checked_at is not None
        and check.checked_at == answer.reset
        and check.checked_at <= check.end
        and now < check.valid_until
        and not check.missed
        and not check.retired_at
    ):
        return check.checked_at
    return None


def _repairs(conn: psycopg.Connection, records: dict[str, Record], now: datetime) -> None:
    """Keep observed repair starts and their actual results. A goal may be manual."""
    by_signature = {r.signature: r for r in records.values() if r.signature and not r.ambiguous and r.issue}
    if not by_signature:
        return
    rows = conn.execute(
        "SELECT signature,issue_ref,goal_started_at,goal_ended_at,verified_at,regressed_at FROM planner.health_problem "
        "WHERE goal_started_at <= %s AND signature=ANY(%s) AND issue_ref IS NOT NULL",
        (now, list(by_signature)),
    )
    for signature, ref, started, ended, verified, regressed in rows:
        item = by_signature[signature]
        if ref != item.issue or started < item.opened_at:
            continue
        results = [(ended, "failed"), (verified, "verified"), (regressed, "regressed")]
        at, outcome = max(((t, result) for t, result in results if t and started <= t <= now), default=(None, None))
        conn.execute(
            "INSERT INTO planner.health_ask_attempt AS a "
            "(generation,episode,signature_hash,action,claimed_at,finished_at,outcome) "
            "VALUES (%s,%s,%s,'repair',%s,%s,%s) ON CONFLICT (generation,signature_hash,action,claimed_at) "
            "DO UPDATE SET outcome=excluded.outcome,finished_at=excluded.finished_at "
            "WHERE a.episode=excluded.episode AND (a.finished_at IS NULL OR a.finished_at < excluded.finished_at) "
            "AND excluded.finished_at IS NOT NULL",
            (GENERATION, item.episode, digest(signature), started, at, outcome),
        )


def observe(
    conn: psycopg.Connection,
    inputs: "Inputs",
    records: dict[str, Record],
    asks: list[dict],
    now: datetime,
    complete: bool,
) -> None:
    """Keep the original episode after removal and follow it until its own expiry."""
    _repairs(conn, records, now)
    members = [m for ask in asks for m in ask["members"]]
    with conn.cursor() as cur:
        if members:
            cur.executemany(
                "INSERT INTO planner.health_ask_audit (generation,episode,scope_hash,signature_hash,version,asked_at) "
                "VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                [(GENERATION, m["episode"], m["scope"], m["signature"], m["version"], now) for m in members],
            )
        opened = dict(
            cur.execute(
                "SELECT episode,version FROM planner.health_ask_audit WHERE generation=%s AND expired_at IS NULL",
                (GENERATION,),
            )
        )
        for item in records.values():
            if item.episode not in opened or item.decision.status != "expired":
                continue
            proof = complete and opened[item.episode] == item.decision.version
            recovered = _recovered(inputs, item, now) if proof else None
            cur.execute(
                "UPDATE planner.health_ask_audit SET expired_at=%s,recovered_at=%s WHERE generation=%s AND episode=%s",
                (now, recovered, GENERATION, item.episode),
            )
    keep = now - timedelta(days=30)
    conn.execute("DELETE FROM planner.health_ask_audit WHERE expired_at < %s", (keep,))
    conn.execute(
        "DELETE FROM planner.health_ask_attempt a WHERE a.claimed_at < %s AND NOT EXISTS ("
        "SELECT 1 FROM planner.health_ask_audit b WHERE b.generation=a.generation AND b.episode=a.episode)",
        (keep,),
    )


def overdue(conn: psycopg.Connection, now: datetime, mode: str | None) -> dict[str, dict[str, str]]:
    """Use the owners' retry and reconciliation deadlines. One identity per outstanding attempt."""
    from meta_harness.health import dispatch, filing

    results: dict[str, dict[str, str]] = {"tracker": {}, "repair": {}}
    pending = conn.execute(
        "SELECT episode,target,step,started_at FROM planner.health_tracker_step "
        "WHERE generation=%s AND state='pending' AND started_at <= %s",
        (GENERATION, now - dispatch.OVERDUE),
    )
    for episode, target, step, started in pending:
        results["tracker"][digest(f"{episode}:{target}:{step}")] = (started + dispatch.OVERDUE).isoformat()
    starts = conn.execute(
        "SELECT claim,claimed_at FROM planner.health_start WHERE state IN ('intent','sending') AND claimed_at <= %s",
        (now - dispatch.OVERDUE,),
    )
    for claim, started in starts:
        results["repair"][digest(str(claim))] = (started + dispatch.OVERDUE).isoformat()
    reads = conn.execute(
        "SELECT signature,issue_read_at FROM planner.health_problem WHERE issue_ref IS NOT NULL "
        "AND (issue_read_error IS NOT NULL OR issue_missing_at IS NOT NULL) AND issue_read_at <= %s "
        "AND (state=ANY(%s) OR (state=%s AND dismissed_reason=%s AND dismissed_until IS NULL))",
        (now - filing.READ_FAILED_EVERY, [rules.FILED, rules.FIXING], rules.DISMISSED, filing.CLOSED_REASON),
    )
    for signature, at in reads:
        results["tracker"][digest(signature)] = (at + filing.READ_FAILED_EVERY).isoformat()
    if mode == filing.AUTOMATIC:
        failures = conn.execute(
            "SELECT signature,filing_tried_at FROM planner.health_problem "
            "WHERE state=%s AND kind=%s AND priority=%s AND applies AND filing_error IS NOT NULL "
            "AND filing_tried_at < %s AND (filing_since IS NULL OR filing_since < %s) AND last_seen >= %s "
            "AND (shared_work IS NOT TRUE OR kind_chosen IS NOT NULL)",
            (
                rules.SUGGESTED,
                rules.DEFECT,
                rules.HIGH,
                now - filing.RETRY_AFTER,
                now - filing.FILING_HOLDS,
                filing._deployed(conn, now),
            ),
        )
        for signature, at in failures:
            results["tracker"][digest(signature)] = (at + filing.RETRY_AFTER).isoformat()
    return results


def _ledger(conn: psycopg.Connection) -> dict[str, dict]:
    """Read the evidence once for all spans. The trial can contain many samples of the same request."""
    with conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute("SELECT * FROM planner.health_ask_audit WHERE generation=%s", (GENERATION,))
        ledger = {str(row["episode"]): {**row, "attempts": []} for row in rows}
        for attempt in cur.execute(
            "SELECT episode,signature_hash,action,manual,permitted,claimed_at,finished_at,outcome "
            "FROM planner.health_ask_attempt "
            "WHERE generation=%s ORDER BY claimed_at",
            (GENERATION,),
        ):
            row = ledger.get(str(attempt["episode"]))
            if row and row["signature_hash"] == attempt["signature_hash"]:
                row["attempts"].append(attempt)
        return ledger


def _attempts_known(member: dict, attempts: list[dict], at: datetime, through: datetime) -> bool:
    """A message alone neither dates a failed try nor identifies the actor."""
    for attempt in attempts:
        claimed = attempt["claimed_at"]
        finished = attempt["finished_at"]
        if claimed <= through and attempt["action"] == "file" and (not finished or not claimed <= finished <= through):
            return False
    for error, action in (("filing_error", "file"), ("fix_error", "repair")):
        if member[error] and not any(
            a["action"] == action and a["outcome"] in ("failed", "regressed") and a["finished_at"] <= at
            for a in attempts
        ):
            return False
    return True


def _covered(ask: dict, ledger: dict[str, dict], at: datetime, through: datetime) -> bool:
    """A later matching episode cannot supply an earlier request's missing evidence."""
    if (
        not isinstance(ask.get("members"), list)
        or not ask["members"]
        or ask.get("missing") != []
        or ask.get("mode") not in ("off", "ask", "automatic")
        or not isinstance(ask.get("authority"), bool)
    ):
        return False
    for member in ask["members"]:
        if not isinstance(member, dict):
            return False
        row = ledger.get(str(member.get("episode")))
        if (
            not row
            or row["asked_at"] > at
            or row["scope_hash"] != member.get("scope")
            or row["signature_hash"] != member.get("signature")
            or row["version"] != member.get("version")
            or member.get("status") not in ("active", "watching", "expired")
            or not {"owner", "step", "reason", "permission", "revision"} <= member.keys()
            or not all(
                isinstance(member.get(field), bool)
                for field in ("held", "blocked", "automatic", "confirmed_bug", "filing_error", "fix_error")
            )
            or not _attempts_known(member, row["attempts"], at, through)
        ):
            return False
    return True


def complete(conn: psycopg.Connection, since: datetime, now: datetime) -> bool:
    """Check every live ask, including removed requests and the span crossing the trial start.

    trial._covered checks the clock and owner coverage. A complete empty list is valid;
    a missing list, an unmatched episode or an unrecorded attempt outcome is not.
    """
    # A claim and a successful write can both fall between samples, without
    # ever producing a request. A claim after the last sample must wait for
    # another sample before the switch, even when the list stayed empty.
    unsafe = conn.execute(
        "SELECT 1 FROM planner.health_ask_attempt a "
        "LEFT JOIN planner.health_ask_audit b USING (generation,episode) "
        "LEFT JOIN planner.health_followup f USING (generation,episode) "
        "WHERE a.generation=%s AND a.action='file' "
        "AND (a.claimed_at >= %s OR a.finished_at >= %s) "
        "AND (a.finished_at IS NULL OR a.finished_at NOT BETWEEN a.claimed_at AND %s "
        "OR (a.outcome='filed' AND (a.permitted IS NOT TRUE "
        "OR a.finished_at >= LEAST(b.recovered_at,b.expired_at,f.expired_at)))) LIMIT 1",
        (GENERATION, since, since, now),
    ).fetchone()
    if unsafe:
        return False
    ledger = _ledger(conn)
    spans = conn.execute(
        "SELECT started_at,complete,facts FROM planner.health_comparison WHERE generation=%s AND started_at <= %s "
        "AND started_at >= (SELECT max(started_at) FROM planner.health_comparison "
        "WHERE generation=%s AND started_at <= %s)",
        (GENERATION, now, GENERATION, since),
    )
    seen = False
    for at, valid, facts in spans:
        seen = True
        current = facts.get("current")
        asks = facts.get("requests", [])
        if not valid or not isinstance(current, list) or not isinstance(asks, list):
            return False
        if not all(isinstance(k, str) for k in current) or not all(
            isinstance(ask, dict) and isinstance(ask.get("ask"), str) for ask in asks
        ):
            return False
        if Counter(current) != Counter(ask["ask"] for ask in asks) or not all(
            _covered(ask, ledger, at, now) for ask in asks
        ):
            return False
    return seen


def _outcome(ask: dict, ledger: dict[str, dict], at: datetime, through: datetime) -> dict:
    """Require positive evidence for every member; neither removal nor a suggested step proves success."""
    rows = [ledger[m["episode"]] for m in ask["members"]]
    acted = min((r["acted_at"] for r in rows if r["acted_at"]), default=None)
    recovered = [r["recovered_at"] for r in rows]
    recovery = max(recovered) if all(t and at < t <= through for t in recovered) else None
    attempts = [attempt for row in rows for attempt in row["attempts"]]
    member = ask["members"][0]
    alternative = (
        len(rows) == 1
        and ask["ask"].startswith("file_health_issue:")
        and member["automatic"]
        and member["confirmed_bug"]
        and not member["held"]
        and not member["blocked"]
        and member["status"] == "active"
    )
    avoided = alternative and any(
        not a["manual"]
        and a["permitted"]
        and a["outcome"] == "filed"
        and at <= a["claimed_at"] <= a["finished_at"] <= through
        and (not acted or a["finished_at"] < acted)
        and (not rows[0]["expired_at"] or a["finished_at"] < rows[0]["expired_at"])
        and (not rows[0]["recovered_at"] or a["finished_at"] < rows[0]["recovered_at"])
        for a in attempts
    )
    return {
        "acted_at": acted,
        "human_action": next((r["human_action"] for r in rows if r["acted_at"] == acted), None),
        "recovered_at": recovery,
        "resolved_before_action": bool(recovery and (not acted or recovery < acted)),
        "automatic_alternative": "file" if alternative else None,
        "attempts": attempts,
        "avoidable": avoided,
    }


def report(conn: psycopg.Connection, spans: list[dict]) -> dict[str, Any]:
    """Count positive results once per grouped request and episode, not once per comparison pass."""
    ledger = _ledger(conn)
    cases = {}
    for span in spans:
        for ask in span["facts"].get("requests", []):
            at = span["started_at"]
            key = (ask["ask"], tuple(m["episode"] for m in ask["members"]), tuple(ask["missing"]))
            if key in cases:
                continue
            case = cases[key] = {**ask, "asked_at": at, "complete": False}
            through = spans[-1]["sampled_at"]
            if span["complete"] and _covered(ask, ledger, at, through):
                case.update(_outcome(ask, ledger, at, through), complete=True)
    known = [case for case in cases.values() if case["complete"]]
    return {
        "requests": list(cases.values()),
        "resolved_before_action": sum(case["resolved_before_action"] for case in known) or None,
        "required_authority": sum(case["authority"] for case in known) or None,
        "avoidable": sum(case["avoidable"] for case in known) or None,
    }
