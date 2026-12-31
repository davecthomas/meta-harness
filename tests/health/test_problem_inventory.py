"""The cleanup includes quiet problems and shared names without copying the log into its audit."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest

from meta_harness import migrations
from meta_harness.edge import slow
from meta_harness.health import decisions, policy, problem_inventory, store

pytestmark = pytest.mark.db
NOW = datetime(2026, 12, 30, tzinfo=UTC)


@pytest.fixture
def problems(conn: psycopg.Connection) -> psycopg.Connection:
    migrations.apply(conn)
    conn.execute("TRUNCATE planner.health_problem CASCADE")
    conn.execute(
        "INSERT INTO planner.health_problem (signature,template_signature,split_from,service,level,message,"
        "kind,kind_chosen,fix_at,first_seen,last_seen,summary) VALUES "
        "('a','older','shared','planner','ERROR','private message','setup','setup','config:repos',%s,%s,'private'),"
        "('b','shared',NULL,'planner','ERROR','private message','setup','setup','config:repos',%s,%s,NULL)",
        (NOW - timedelta(days=9), NOW - timedelta(days=8), NOW, NOW),
    )
    return conn


def _record(signature: str) -> decisions.Record:
    return decisions.result(
        f"scope:{signature}",
        "planner",
        "setup",
        policy.Decision(1, "active", "setup", NOW, "normal"),
        None,
        NOW,
        NOW + decisions.MINUTE,
        row={},
        filing="ask",
        signature=signature,
        fix_at="config:repos",
        confirmed=True,
    )


def _preview(conn: psycopg.Connection, records: list[decisions.Record]) -> dict[str, dict[str, Any]]:
    current = store.listed(conn, NOW)
    rows = {r["signature"]: r for r in current + store.listed(conn, NOW, quiet=True)}
    grouped = decisions.grouped({r.key: r for r in records}, {})
    with conn.transaction():
        conn.execute("SET TRANSACTION READ ONLY")
        items = list(problem_inventory.inventory(conn, {r.key: r for r in grouped}, rows, current, "ask", now=NOW))
    assert len({item["id"] for item in items}) == len(items)
    return {item["id"]: item for item in items}


def test_a_quiet_choice_and_all_aliases_survive_paging(
    problems: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store, "PAGE", 1)
    assert [p["signature"] for p in store.listed(problems, NOW)] == ["b"]
    preview = _preview(problems, [_record("a"), _record("b")])
    assert preview["problem:a"]["key"] == "scope:a"
    assert preview["alias:shared"]["members"] == ["a", "b"]
    assert preview["alias:older"]["after"] == "a"
    assert preview["summary:a"]["reason"] == "superseded"
    # The more recent report represents both settings on the shared card.
    assert preview["ask:check_health:b"]["members"] == ["scope:a", "scope:b"]
    assert "private" not in str(preview)


def test_unmatched_members_block_cleanup_and_keep_the_summary(problems: psycopg.Connection) -> None:
    preview = _preview(problems, [_record("a")])
    assert preview["problem:b"]["blocked"]
    assert preview["alias:shared"]["blocked"]
    assert preview["summary:a"]["reason"] == "retained"


def test_a_repair_keeps_its_own_summary_and_link(problems: psycopg.Connection) -> None:
    problems.execute("UPDATE planner.health_problem SET issue_ref='VL-12' WHERE signature='a'")
    preview = _preview(problems, [_record("a"), _record("b")])
    assert preview["summary:a"]["reason"] == "retained"
    assert preview["problem:a"]["links"] == ["VL-12"]


@pytest.mark.parametrize(("count", "blocked", "scopes"), [(3, False, ["GET /a", "GET /b", "GET /c"]), (4, True, [])])
def test_a_slow_page_summary_needs_every_named_route_and_no_missing_members(
    problems: psycopg.Connection, count: int, blocked: bool, scopes: list[str]
) -> None:
    message = f"Reads of {count} pages ran over 0.5s in the last hour. The slowest: /a 2.00s, /b 1.20s, /c 0.90s"
    problems.execute(
        "UPDATE planner.health_problem SET logger=%s, message=%s, kind='defect', kind_chosen=NULL WHERE signature='b'",
        (slow.MANY, message),
    )
    routes = [
        replace(_record("page-a"), key="GET /a", kind="latency"),
        replace(_record("page-b"), key="GET /b", kind="latency"),
        replace(_record("page-c"), key="GET /c", kind="latency"),
    ]
    row = _preview(problems, [_record("a"), *routes])["problem:b"]
    assert row["blocked"] is blocked
    assert row["scopes"] == scopes
