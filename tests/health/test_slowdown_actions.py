# ruff: noqa: F811 - imported fixtures
"""A slowdown shares a heading, never an issue, assessment or approval."""

import asyncio
from dataclasses import replace

import psycopg
import pytest

from meta_harness import errors
from meta_harness.health import (
    causes,
    decision_store,
    decisions,
    delivery,
    filing,
    latency,
    policy,
    presentation,
    selection,
    store,
)
from meta_harness.planner import actions

from .test_filing import HEALTH, Emitted, Model, Tracker, _row, named_work, offline  # noqa: F401
from .test_filing_authorization import SIG, live  # noqa: F401
from .test_store import NOW, conn, migrated  # noqa: F401

pytestmark = pytest.mark.db
MINUTE = decisions.MINUTE


def _route(key: str, signature: str, step: decisions.Step, slow: int) -> decisions.Record:
    sample = latency.Sample(
        10, slow, slow / 10, frozenset((NOW - 10 * MINUTE, NOW - 5 * MINUTE)), NOW - 8 * MINUTE, NOW - MINUTE, 0
    )
    decision = policy.Decision(1, "active", "slow", NOW, "high", sample=sample)
    record = decisions.result(
        key, "edge", "latency", decision, None, NOW, NOW + MINUTE, row={}, filing="ask", signature=signature
    )
    return replace(record, step=step)


@pytest.fixture
def routes(conn: psycopg.Connection, live: decisions.Record) -> list[decisions.Record]:
    assess = _route("GET /v1/a", SIG, decisions.Step("muxxy", "assess"), 5)
    file = _route("GET /v1/b", "sig-b", decisions.Step("person", "file"), 6)
    send = _route("GET /v1/c", "sig-c", decisions.Step("person", "send"), 7)
    grouped = decisions.grouped({assess.key: assess, file.key: file, send.key: send}, {})
    conn.execute("DELETE FROM planner.health_decision WHERE scoped_key=%s", (live.key,))
    for route in grouped:
        decision_store.save(conn, route, {}, None, live=False)
    return grouped


def test_one_card_keeps_each_routes_buttons_links_and_needs(
    conn: psycopg.Connection, routes: list[decisions.Record]
) -> None:
    assess, file, send = routes
    row = store.one(conn, SIG, NOW)
    issue = {"ref": "jira:VL-3", "url": "https://tracker.example/VL-3"}
    found = presentation.listed(
        conn,
        [
            row,
            {**row, "signature": file.signature},
            {**row, "signature": send.signature, "issue": issue, "buttons": ["send"]},
        ],
        now=NOW,
    )
    [card] = causes.grouped(found)
    assert card["attention"] and card["buttons"] == [] and card["selection"] == []
    by_signature = {route["signature"]: route for route in card["routes"]}
    assert "file_issue" not in by_signature[assess.signature]["buttons"]
    assert "file_issue" in by_signature[file.signature]["buttons"]
    assert "send" in by_signature[send.signature]["buttons"]
    assert by_signature[send.signature]["issue"] == issue
    assert by_signature[send.signature]["evidence"]["slow"] == 7
    needs = actions.for_health(found, "ask")
    assert len(needs) == 2
    assert {n["action"]: (n["signature"], n["selection"]) for n in needs} == {
        "file_health_issue": (file.signature, [selection.member(file).model_dump(mode="json")]),
        actions.SEND_TO_SELF_HEALING: (send.signature, [selection.member(send).model_dump(mode="json")]),
    }
    assert actions.for_health(found, "off") == []


def test_an_overdue_route_does_not_hide_or_authorize_a_sibling(
    conn: psycopg.Connection, routes: list[decisions.Record]
) -> None:
    _, file, send = routes
    decision_store.save(conn, replace(send, valid_until=NOW), {}, send, live=False)
    row = store.one(conn, SIG, NOW)
    found = presentation.listed(
        conn,
        [{**row, "signature": file.signature}, {**row, "signature": send.signature, "buttons": ["send"]}],
        now=NOW,
    )
    assert len(causes.grouped(found)) == 3
    [unknown] = [r for r in found if r["freshness"] == "unknown"]
    assert unknown["signature"] == send.signature and "send" not in unknown["buttons"]
    [need] = actions.for_health(found, "ask")
    assert need["signature"] == file.signature and need["valid_until"] == file.valid_until.isoformat()


def test_each_new_approval_gets_one_notice_even_when_the_first_route_needs_none(
    conn: psycopg.Connection, routes: list[decisions.Record]
) -> None:
    _, file, send = routes
    with conn.transaction(force_rollback=True):
        conn.execute("TRUNCATE planner.health_notice")
        decision_store.save(conn, file, {}, None, live=True)
        decision_store.save(conn, send, {}, None, live=True)
        notices = delivery.notices(conn, "root@example.com", NOW)
        assert len(notices) == 2
        assert notices[0]["notification_id"] != notices[1]["notification_id"]
        [alone] = decisions.grouped({file.key: file}, {file.key: file})
        decision_store.save(conn, alone, {}, file, live=True)
        assert len(delivery.notices(conn, "root@example.com", NOW)) == 2


@pytest.mark.parametrize(("index", "action"), [(1, "file"), (2, "send"), (0, "dismiss")])
def test_only_the_current_route_can_be_selected(
    conn: psycopg.Connection, routes: list[decisions.Record], index: int, action: str
) -> None:
    route = routes[index]
    command = selection.Command(selection=[selection.member(route)])
    assert selection.require(conn, route.signature, command, action, now=NOW) == [route.signature]
    whole = selection.Command(selection=[selection.member(member) for member in routes])
    with pytest.raises(errors.NotNow):
        selection.require(conn, route.signature, whole, action, now=NOW)
    with pytest.raises(errors.NotNow):
        selection.require(conn, routes[index - 1].signature, command, action, now=NOW)
    [alone] = decisions.grouped({route.key: route}, {route.key: route})
    decision_store.save(conn, alone, {}, route, live=False)
    with pytest.raises(errors.NotNow):
        selection.require(conn, route.signature, command, action, now=NOW)


def test_grouping_does_not_block_a_routes_code_check(conn: psycopg.Connection, routes: list[decisions.Record]) -> None:
    model, tracker = Model(), Tracker()
    assert asyncio.run(filing.file_due(tracker, Emitted(), HEALTH, model.transport(), NOW)) == []
    assert len(model.asked) == 1 and tracker.created == []
    assert _row(conn)["assessment"]["key"] == routes[0].key
