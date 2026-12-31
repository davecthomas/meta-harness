"""Local records that can identify a repair even after its issue changed goals."""

from collections.abc import Iterator
from typing import LiteralString

import psycopg
from psycopg.rows import dict_row


def _read(conn: psycopg.Connection, query: LiteralString, page: int) -> Iterator[dict]:
    """Page through one stable result without loading issue bodies into the replay."""
    with conn.cursor(name="repair_history", row_factory=dict_row) as cur:
        cur.itersize = page
        yield from cur.execute(query)


def goals(conn: psycopg.Connection, page: int) -> Iterator[dict]:
    return _read(
        conn,
        "SELECT id, source, audience, label, watch, goal_type, status, plan_task_id, "
        "ARRAY(SELECT i->>'ref' FROM jsonb_array_elements(plan_issues) i) AS refs "
        "FROM planner.goal WHERE audience='sysadmin' ORDER BY id",
        page,
    )


def links(conn: psycopg.Connection, page: int) -> Iterator[dict]:
    """Include removed issues, completed parts of undone splits and previous membership."""
    return _read(
        conn,
        "SELECT ref, goal_id, task_id, state, dropped, split_into, "
        "ARRAY(SELECT i->>'ref' FROM jsonb_array_elements(split_undone) i) AS done "
        "FROM planner.issue_link UNION ALL "
        "SELECT ref, goal_id, NULL, 'moved', true, NULL, '{}' FROM planner.issue_moved ORDER BY ref, goal_id, state",
        page,
    )


def plans(conn: psycopg.Connection, page: int) -> Iterator[dict]:
    """A review or plan can cover several issues. Keep that version's inputs, not today's goal."""
    return _read(
        conn,
        "SELECT p.goal_id, p.version, p.task_id, p.created, "
        "ARRAY(SELECT i->>'ref' FROM jsonb_array_elements(p.issues) i) AS refs, "
        "ARRAY(SELECT r.task_id FROM planner.plan_review r WHERE r.goal_id=p.goal_id AND r.version=p.version "
        "AND r.task_id IS NOT NULL ORDER BY r.task_id) AS reviews, "
        "ARRAY(SELECT jsonb_build_object('ref', i->'ref', 'drafts', i->'replaced_by') "
        "FROM jsonb_array_elements(p.items) i WHERE i->>'decision'='split') AS splits "
        "FROM planner.plan p ORDER BY p.goal_id, p.version",
        page,
    )


def filings(conn: psycopg.Connection, page: int) -> Iterator[dict]:
    """Include split roots with no ref, and attempts interrupted before a tracker reply."""
    return _read(
        conn,
        "SELECT key, goal_id, ref, repo, filed_at, not_completed IS NOT NULL AS retry, "
        "jsonb_array_length(drafted->'split'->'parts') AS parts FROM planner.filing ORDER BY key",
        page,
    )
