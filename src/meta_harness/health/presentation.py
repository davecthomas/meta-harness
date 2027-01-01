"""Project one generation onto the existing Health, brief and Needs you responses."""

from datetime import UTC, datetime
from typing import Any

import psycopg
from pydantic_core import to_jsonable_python

from meta_harness.events import following, problem
from meta_harness.health import (
    checks,
    decision_store,
    decisions,
    delivery,
    destination,
    policy,
    rules,
    selection,
    store,
)
from meta_harness.health.decisions import GENERATION, LEVELS, Record

_REASONS = {
    "coverage": "Muxxy is missing reports for this period.",
    "availability": "Muxxy cannot confirm that requests are succeeding.",
    "not_heard": "The planner lost its connection to the event service. The status may be out of date.",
    "overdue": "The next check is overdue.",
    "quiet": "The problem has not happened again during the observation period.",
    "recovered": "The latest checks passed.",
    "no_traffic": "Nobody tried this page again during the observation period.",
    "superseded": "This check no longer runs.",
    "repeat": "The problem occurred on several days this week.",
    "insufficient": "Muxxy is watching for another failure.",
    "slow": "Recent requests to this page are still slow.",
    "blocked": "A service failure is blocking work.",
    "setup_unchecked": "Muxxy cannot check this setting directly.",
    "setup": "The latest check still found a problem with this setting or permission.",
    "defect": "The operation failed repeatedly.",
    "outage": "A service that Muxxy depends on is not responding.",
    "work": "The same failure affected several tasks.",
    "loss": "Muxxy lost events and has not accounted for them yet.",
    "monitoring": "The next health report is overdue.",
    "scheduled": "The last two checks failed.",
    "event": "An event check failed.",
    "regression": "The problem returned after a fix.",
}


def _description(item: Record) -> str:
    if (
        item.kind == rules.SETUP
        and item.fix_at
        and item.fix_at.startswith((destination.CONFIG, destination.ENVIRONMENT))
    ):
        return f"Setting: {item.fix_at.partition(':')[2]}"
    if item.kind == "latency":
        return f"Slow reads on {item.key}"
    if item.kind == "impact":
        return "A service failure blocked work on a task."
    if item.kind in ("scheduled", "event"):
        return f"Check: {item.key.split(':', 2)[-1]}"
    if item.kind == "monitoring":
        return f"Missing health reports from {item.source}"
    return f"Problem reported by {item.source}"


def _standalone(item: Record) -> dict[str, Any]:
    """A confirmed block or missing feed may have no log line at all."""
    return {
        "signature": item.signature or f"health-{item.episode}",
        "service": item.source,
        "message": _description(item),
        "kind": item.kind if item.kind in rules.KINDS else rules.DEFECT,
        "kind_chosen": False,
        "logger": "",
        "path": "",
        "line": None,
        "level": "ERROR",
        "state": rules.SEEN,
        "first_seen": item.opened_at.isoformat(),
        "last_seen": item.decision.end.isoformat(),
        "counts": {"hour": 0, "day": 0, "week": 0},
        "tasks": list(item.blocked),
        "goals": [],
        "tasks_usd": "0",
        "fix_at": item.fix_at,
        "trend": None,
        "summary": "",
        "search": "",
        "under": "",
        "held": "",
        "regressed": {"count": 0, "seen": 0, "at": None},
        "refiled": "",
        "goal_id": "",
        "task_id": "",
        "pattern": False,
        "issue": None,
        "check": None,
        "fix": None,
        "fix_error": "",
        "filing_error": "",
        "filing_waits": False,
        "left_out": None,
        "goal_ended": None,
        "dismissed": None,
    }


def project(item: Record, group: list[Record], row: dict[str, Any] | None) -> dict[str, Any]:
    answer = item.decision
    reason = _REASONS.get(answer.reason, answer.reason.replace("_", " "))
    # A shared log call keeps only its latest message. Choices apply to the signature,
    # but that message and its log search belong to one service and setting.
    log = row
    if (
        row
        and item.kind == rules.SETUP
        and (problem.source_id(row.get("service") or "") != item.source or row.get("fix_at") != item.fix_at)
    ):
        log = None
    shown = dict(log) if log else _standalone(item)
    if row and not log:
        shown.update({k: row[k] for k in ("kind_chosen", "state", "dismissed", "buttons") if k in row})
    if item.kind in rules.KINDS:
        shown["kind"] = item.kind
    if item.fix_at:
        shown["fix_at"] = item.fix_at
    if len(item.members) > 1 and item.targets() == (item.key,):
        # Don't hide an overdue route under an active heading between passes.
        if len(group) == len(item.members) and all(m.decision.status == "active" for m in group):
            shown["slowdown"] = item.members[0]
        group = [item]
    buttons = ["open_logs"] if log else []
    for action in ("file", "send", "dismiss", "undismiss"):
        button = "file_issue" if action == "file" else action
        if button in (shown.get("buttons") or ()) and all(selection.allows(m, action) for m in group):
            if len(group) == 1 or action in ("dismiss", "undismiss"):
                buttons.insert(0, button)
    if row and all(selection.allows(m, "kind") for m in group):
        buttons.append("kind")
    shown.update(
        freshness=answer.status,
        freshness_reason=reason,
        peak_priority=item.peak,
        applies=answer.status == "active",
        applies_reason=reason,
        priority=answer.priority,
        evidence=to_jsonable_python(answer.sample),
        last_known=to_jsonable_python(answer.last_known),
        observed_through=answer.end.isoformat(),
        valid_until=until.isoformat() if (until := min(m.valid_until for m in group)) < policy.NO_DEADLINE else None,
        attention=item.step.owner == "person",
        decision_action=item.step.action,
        decision_owner=item.step.owner,
        blocked=list(item.blocked),
        tasks=list(dict.fromkeys([*item.blocked, *shown.get("tasks", [])])),
        buttons=buttons,
        selection=[selection.member(m).model_dump(mode="json") for m in group],
        recommended="",
        why_first="",
        next_step=reason,
    )
    return shown


def safety_rows(current: dict[str, Record]) -> dict[str, dict[str, Any]]:
    """The fallback keeps its own log actions. Safety status never supplies a command or a second ask."""
    result = {}
    for key, item in current.items():
        if delivery.safety(item):
            row = project(item, [item], None)
            row.update(
                # A shared log signature may already have a legacy card and a repair link.
                signature=f"health-{item.episode}",
                safety_only=True,
                attention=False,
                buttons=[],
                selection=[],
                decision_action=None,
                decision_owner=None,
            )
            result[key] = row
    return result


def _rows(
    conn: psycopg.Connection, generation: decision_store.Generation, now: datetime, *, quiet: bool = False
) -> list[dict[str, Any]]:
    rollback = generation.run_id if generation.live == "legacy" else None
    return store.listed(conn, now, quiet=quiet, rollback=rollback, candidates=generation.live == GENERATION)


def listed(
    conn: psycopg.Connection,
    rows: list[dict[str, Any]] | None = None,
    *,
    now: datetime | None = None,
    generation: decision_store.Generation | None = None,
) -> list[dict[str, Any]]:
    """Keep the live policy authoritative through the trial and after a rollback."""
    generation = generation or decision_store.generation(conn)
    at = now or datetime.now(UTC)
    if generation.live == "legacy" and not generation.rolled_back:
        return rows if rows is not None else _rows(conn, generation, at)
    current = (
        {key: item.current(at) for key, item in decision_store.load(conn).items()}
        if generation.live == GENERATION or generation.rolled_back
        else {}
    )
    if generation.rolled_back:
        legacy = rows if rows is not None else _rows(conn, generation, at)
        return [*safety_rows(current).values(), *legacy]
    heard = following.hears()
    if not heard or not generation.completed_at or generation.live != GENERATION:
        answer = policy.Decision(1, "unknown", "coverage" if heard else "not_heard", at)
        current["monitor:pass"] = decisions.result(
            "monitor:pass", "planner", "monitoring", answer, None, at, at, row={}, filing="off"
        )
    return projected(current, store.candidates(conn, at) if rows is None else {row["signature"]: row for row in rows})


def projected(current: dict[str, Record], by_signature: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Use the same grouping and order for a cleanup preview and a live read."""
    result = []
    for item in current.values():
        group = [current[k] for k in item.members if k in current] or [item]
        result.append(project(item, group, by_signature.get(item.signature)))
    return sorted(
        result, key=lambda r: (r["attention"], LEVELS.index(r["priority"]), r["last_seen"] or ""), reverse=True
    )


def page(conn: psycopg.Connection) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Resolve older choices and current reports against one generation, with no duplicate cards."""
    generation = decision_store.generation(conn)
    now = datetime.now(UTC)
    rows = _rows(conn, generation, now)
    older = _rows(conn, generation, now, quiet=True)
    if generation.live == "legacy":
        return listed(conn, rows, now=now, generation=generation), older
    current = listed(conn, rows + older, now=now, generation=generation)
    old_keys = {row["signature"] for row in older}
    found, quiet = [], []
    for item in current:
        target = quiet if item["signature"] in old_keys and item["freshness"] == "expired" else found
        target.append(item)
    return found, quiet


def unrelated_settings(conn: psycopg.Connection, reports: list[dict]) -> list[dict]:
    """Leave unmatched warnings on the settings list. A matched setting has one owner, even when overdue."""
    if decision_store.generation(conn).live != GENERATION:
        return reports
    from meta_harness.health import setup_feed

    rows = conn.execute(
        "SELECT d.record->>'source', d.record->>'fix_at', "
        "CASE WHEN d.record->>'signature'=%s THEN %s ELSE p.path END FROM planner.health_decision d "
        "LEFT JOIN planner.health_problem p ON p.signature = d.record->>'signature' "
        "WHERE d.generation=%s AND d.record->>'kind'=%s AND d.record->>'fix_at' IS NOT NULL",
        (setup_feed.FALLBACK, checks.SETTINGS_CHECK, GENERATION, rules.SETUP),
    )
    owned = {(source, checks.setting({"fix_at": place, "path": path})) for source, place, path in rows}
    return [
        {
            **report,
            "defaulted": [
                entry
                for entry in report.get("defaulted") or ()
                if (problem.source_id(report.get("service") or ""), entry.get("setting")) not in owned
            ],
        }
        for report in reports
    ]


def preview(conn: psycopg.Connection, lines: rules.Lines, now: datetime | None = None) -> dict[str, Any]:
    """Replay the saved sample with the proposed high lines. This read never grants a permission."""
    generation = decision_store.generation(conn)
    if generation.live == "legacy":
        return store.preview(conn, lines, now)
    now = now or datetime.now(UTC)
    rows = {p["signature"]: p for p in store.listed(conn, now)}
    high = []
    count = 0
    for item, facts in decision_store.defects(conn):
        current = item.current(now)
        if current.dismissed or current.decision.status != "active":
            continue
        count += 1
        answer = policy.decide(facts, None, lines, item.evaluated_at)
        if answer and answer.priority == rules.HIGH:
            row = rows.get(item.signature) or _standalone(item)
            high.append(
                {
                    "signature": row["signature"],
                    "service": row["service"],
                    "says": row["summary"] or row["message"],
                    "high_now": current.decision.priority == rules.HIGH,
                }
            )
    return {"high": high, "defects": count, "earlier": 0}
