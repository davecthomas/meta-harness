"""What each run used, harvested from its events, for the Costs page's comparison (compare.py).

A run's `run_provenance` names its tier, each `model_call` its tokens and what they cost, and `run_finished` its
end. A run's span is its first event to its last: the time a hosted harness would bill as session time. Each
harvest reads the events after the position the last one reached, as the model cost harvest does, and an event
is counted once however a harvest ends.
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Any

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
        _add(conn, [e for e in seen if ids[id(e)] in fresh])
        position = max(int(event["position"]) for event in seen)
        store.add(conn, SOURCE, [], position)
        counted += len(fresh)
        if len(seen) < PAGE:
            break
    return counted


def _add(conn: psycopg.Connection, found: list[dict]) -> None:
    """Add a page's events to each run's span and token counts, one row per run and per model."""
    spans: dict[str, list[Any]] = {}
    used: dict[tuple[str, str, str], list[Any]] = {}
    for event in found:
        payload = event.get("payload") or {}
        run_id = str(event.get("run_id") or payload.get("run_id") or "")
        if not run_id:
            continue
        at = _time(event)
        span = spans.setdefault(run_id, [None, at, at])
        span[1], span[2] = min(span[1], at), max(span[2], at)
        if event["event_type"] == "run_provenance":
            span[0] = payload.get("tier") or span[0]
        elif event["event_type"] == "model_call" and payload.get("model"):
            row = used.setdefault(
                (run_id, str(payload.get("engine") or ""), str(payload["model"])), [0] * len(TOKENS) + [Decimal(0)]
            )
            for i, name in enumerate(TOKENS):
                row[i] += int(payload.get(name) or 0)
            row[-1] += Decimal(str(payload.get("usd") or 0))
    if spans:
        conn.cursor().executemany(
            "INSERT INTO costs.run_span (run_id, tier, first_at, last_at) VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (run_id) DO UPDATE SET tier = coalesce(EXCLUDED.tier, costs.run_span.tier), "
            "first_at = LEAST(costs.run_span.first_at, EXCLUDED.first_at), "
            "last_at = GREATEST(costs.run_span.last_at, EXCLUDED.last_at)",
            [(run_id, tier, first, last) for run_id, (tier, first, last) in spans.items()],
        )
    if used:
        added = ", ".join(f"{name} = costs.run_tokens.{name} + EXCLUDED.{name}" for name in (*TOKENS, "usd"))
        conn.cursor().executemany(
            f"INSERT INTO costs.run_tokens (run_id, engine, model, {', '.join(TOKENS)}, usd) "
            f"VALUES (%s, %s, %s, {', '.join(['%s'] * len(TOKENS))}, %s) "
            f"ON CONFLICT (run_id, engine, model) DO UPDATE SET {added}",
            [(*key, *row) for key, row in used.items()],
        )


def hours(conn: psycopg.Connection, first: date, last: date) -> float:
    """How many hours the runs that started on the days from first to last ran for, in all."""
    row = conn.execute(
        "SELECT coalesce(sum(extract(epoch FROM last_at - first_at)), 0) FROM costs.run_span "
        "WHERE (first_at AT TIME ZONE 'UTC')::date BETWEEN %s AND %s",
        (first, last),
    ).fetchone()
    return float(row[0]) / 3600


def tokens(conn: psycopg.Connection, first: date, last: date) -> list[dict[str, Any]]:
    """The tokens of the runs that started on the days from first to last, by tier, engine and model."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            f"SELECT s.tier, t.engine, t.model, {', '.join(f'sum(t.{name}) AS {name}' for name in TOKENS)}, "
            "sum(t.usd) AS usd FROM costs.run_tokens t JOIN costs.run_span s USING (run_id) "
            "WHERE (s.first_at AT TIME ZONE 'UTC')::date BETWEEN %s AND %s GROUP BY s.tier, t.engine, t.model",
            (first, last),
        )
        return cur.fetchall()
