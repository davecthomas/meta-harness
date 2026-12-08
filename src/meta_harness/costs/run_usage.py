"""What each run used, harvested from its events, for the Costs page's comparison (compare.py).

A run's `run_provenance` names its tier and its workflow's number, each `model_call` its tokens and what they
cost, and `run_finished` its end. A run is its run id and its workflow's number, since a task sent back numbers
its runs from 1 again in a new workflow: a model call or an end belongs to the latest workflow seen for its run
id, as events are read in the order they were written. A run's span is its first event to its last: the time a
hosted harness would bill as session time. Each harvest reads the events after the position the last one
reached, as the model cost harvest does, and an event is counted once however a harvest ends.
"""

from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, LiteralString, cast

import psycopg
from psycopg.rows import dict_row

from meta_harness.costs import store

SOURCE = "runs"
EVENT_TYPES = "run_provenance,model_call,run_finished"
PAGE = 2000
# The pages one harvest reads at most. A run makes many model calls, so the first harvest on a deployment
# reads a long history: it is spread over several turns, each one committed.
MAX_PAGES = 25
TOKENS = ("input_tokens", "output_tokens", "cached_input_tokens", "cache_write_5m_tokens", "cache_write_1h_tokens")


def harvest(conn: psycopg.Connection, events: Any) -> int:
    """Harvest the run events recorded since the last harvest. Returns how many were counted."""
    with conn.transaction():
        store.lock(conn, SOURCE)
        return _harvest(conn, events)


def _time(event: dict) -> datetime:
    return datetime.fromisoformat(str(event["time_utc"]).replace("Z", "+00:00"))


def _harvest(conn: psycopg.Connection, events: Any) -> int:
    counted = 0
    position = store.position(conn, SOURCE)
    if store.has_counted(conn, SOURCE):
        position = max(0, position - store.MARGIN)
    for _ in range(MAX_PAGES):
        seen = events.read(from_position=position, limit=PAGE, event_type=EVENT_TYPES)["events"]
        if not seen:
            break
        ids = {id(e): str(e.get("event_id") or f"position:{e['position']}") for e in seen}
        fresh = store.claim(conn, SOURCE, [(ids[id(e)], int(e["position"])) for e in seen])
        _add(conn, sorted((e for e in seen if ids[id(e)] in fresh), key=lambda e: int(e["position"])))
        position = max(int(event["position"]) for event in seen)
        store.add(conn, SOURCE, [], position)
        counted += len(fresh)
        if len(seen) < PAGE:
            break
    return counted


def _workflow(payload: dict) -> int:
    """The workflow's number a run_provenance names: 1 for a task's first workflow, or when it names none."""
    found = payload.get("workflow")
    return found if isinstance(found, int) and not isinstance(found, bool) and found >= 1 else 1


def _latest(conn: psycopg.Connection, run_ids: set[str]) -> dict[str, int]:
    """The latest workflow already recorded for each run id."""
    rows = conn.execute(
        "SELECT run_id, max(workflow) FROM costs.run_span WHERE run_id = ANY(%s) GROUP BY run_id", (list(run_ids),)
    ).fetchall()
    return {run_id: workflow for run_id, workflow in rows}


def _add(conn: psycopg.Connection, found: list[dict]) -> None:
    """Add a page's events, in the order written, to each run's span and token counts."""
    named = [(str(e.get("run_id") or (e.get("payload") or {}).get("run_id") or ""), e) for e in found]
    named = [(run_id, e) for run_id, e in named if run_id]
    if not named:
        return
    current = _latest(conn, {run_id for run_id, _ in named})
    spans: dict[tuple[str, int], list[Any]] = {}
    used: dict[tuple[str, int, str, str], list[Any]] = {}
    for run_id, event in named:
        payload = event.get("payload") or {}
        if event["event_type"] == "run_provenance":
            current[run_id] = _workflow(payload)
        workflow = current.setdefault(run_id, 1)
        at = _time(event)
        span = spans.setdefault((run_id, workflow), [None, at, at, False])
        span[1], span[2] = min(span[1], at), max(span[2], at)
        if event["event_type"] == "run_provenance":
            span[0] = payload.get("tier") or span[0]
        elif event["event_type"] == "run_finished":
            span[3] = True
        elif payload.get("model"):
            key = (run_id, workflow, str(payload.get("engine") or ""), str(payload["model"]))
            row = used.setdefault(key, [0] * len(TOKENS) + [Decimal(0)])
            for i, name in enumerate(TOKENS):
                row[i] += int(payload.get(name) or 0)
            row[-1] += Decimal(str(payload.get("usd") or 0))
    conn.cursor().executemany(
        "INSERT INTO costs.run_span (run_id, workflow, tier, first_at, last_at, finished) "
        "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (run_id, workflow) DO UPDATE SET "
        "tier = coalesce(EXCLUDED.tier, costs.run_span.tier), "
        "first_at = LEAST(costs.run_span.first_at, EXCLUDED.first_at), "
        "last_at = GREATEST(costs.run_span.last_at, EXCLUDED.last_at), "
        "finished = costs.run_span.finished OR EXCLUDED.finished",
        [(run_id, workflow, *span) for (run_id, workflow), span in spans.items()],
    )
    if used:
        added = ", ".join(f"{name} = costs.run_tokens.{name} + EXCLUDED.{name}" for name in (*TOKENS, "usd"))
        # Built from TOKENS, the module's own column names, so the statement holds no outside text.
        conn.cursor().executemany(
            cast(
                LiteralString,
                f"INSERT INTO costs.run_tokens (run_id, workflow, engine, model, {', '.join(TOKENS)}, usd) "
                f"VALUES (%s, %s, %s, %s, {', '.join(['%s'] * len(TOKENS))}, %s) "
                f"ON CONFLICT (run_id, workflow, engine, model) DO UPDATE SET {added}",
            ),
            [(*key, *row) for key, row in used.items()],
        )


def _between(first: date, last: date) -> tuple[datetime, datetime]:
    """The days from first to last, as the UTC times a run's end may fall in."""
    return datetime.combine(first, time(), UTC), datetime.combine(last + timedelta(days=1), time(), UTC)


# A run counts on the day it ended, the day the model cost harvest counts its cost, and only once it has
# ended: a run still going has no cost there yet.
ENDED = "s.finished AND s.last_at >= %s AND s.last_at < %s"


def hours(conn: psycopg.Connection, first: date, last: date) -> float:
    """How many hours the runs that ended on the days from first to last ran for, in all."""
    row = conn.execute(
        f"SELECT coalesce(sum(extract(epoch FROM s.last_at - s.first_at)), 0) FROM costs.run_span s WHERE {ENDED}",
        _between(first, last),
    ).fetchone()
    return float(row[0]) / 3600 if row else 0.0


def tokens(conn: psycopg.Connection, first: date, last: date) -> list[dict[str, Any]]:
    """The tokens of the runs that ended on the days from first to last, by tier, engine and model."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            f"SELECT s.tier, t.engine, t.model, {', '.join(f'sum(t.{name}) AS {name}' for name in TOKENS)}, "
            "sum(t.usd) AS usd FROM costs.run_tokens t JOIN costs.run_span s USING (run_id, workflow) "
            f"WHERE {ENDED} GROUP BY s.tier, t.engine, t.model",
            _between(first, last),
        )
        return cur.fetchall()
