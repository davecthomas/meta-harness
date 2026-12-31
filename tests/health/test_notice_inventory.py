"""The switch must account for history without sending it again or borrowing anyone's read receipts."""

import json
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import psycopg
import pytest

from meta_harness import db, migrations
from meta_harness.events import store as events
from meta_harness.health import decision_store, decisions, delivery, filing, notice_inventory, policy
from meta_harness.planner import informs

pytestmark = pytest.mark.db
NOW = datetime(2026, 12, 4, tzinfo=UTC)
OLD = NOW - timedelta(days=10)


@pytest.fixture
def switch(conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch) -> Iterator[psycopg.Connection]:
    migrations.apply(conn)
    events.sync_registry(conn)
    monkeypatch.setattr(notice_inventory, "PAGE", 1)
    tables = (
        "TRUNCATE planner.health_notice, planner.health_transition, planner.health_decision, "
        "planner.health_filed_receipt, planner.inbox_read, planner.health_repair_issue, events.event"
    )
    reset = "UPDATE planner.health_generation SET live='legacy', run_id=NULL, switched_at=NULL, completed_at=NULL"
    conn.execute(tables)
    conn.execute(reset)
    informs.forget()
    try:
        yield conn
    finally:
        conn.execute(tables)
        conn.execute(reset)
        informs.forget()


def _filed(at: datetime = NOW, by: str = "automatic") -> events.NewEvent:
    return events.NewEvent(
        uuid4(), "health_issue_filed", 1, at, "planner", payload={"signature": "old", "ref": "part", "by": by}
    )


class Local:
    def __init__(self, conn: psycopg.Connection) -> None:
        self.conn = conn

    def read(self, after: int, limit: int, before_position: int, **filters: str) -> dict:
        return {"events": events.read(self.conn, filters, after, limit, before_position)}


def _activate(conn: psycopg.Connection, records: dict[str, decisions.Record], *, rollback: bool = False) -> None:
    run = uuid4()
    with conn.transaction():
        decision_store.generation(conn, lock=True)
        rows = notice_inventory.inventory(conn, records, NOW)
        notice_inventory.apply(conn, run, rows, records, NOW, rollback=rollback)
        conn.execute(
            "UPDATE planner.health_generation SET live=%s, run_id=%s, switched_at=%s, completed_at=%s",
            ("legacy" if rollback else decisions.GENERATION, run, NOW, NOW),
        )


def test_an_earlier_part_and_a_late_lower_position_are_in_the_next_complete_scan(switch: psycopg.Connection) -> None:
    episode = uuid4()
    switch.execute(
        "INSERT INTO planner.health_repair_issue (ref, generation, scoped_key, episode, revision, policy_version) "
        "VALUES ('part', 'legacy', 'previous', %s, 1, 1)",
        (episode,),
    )
    with db.session(autocommit=True) as other, other.transaction():
        [late] = events.append(other, [_filed(OLD)])
        [manual] = events.append(switch, [_filed(by="pat")])
        [preview] = notice_inventory.inventory(switch, {}, NOW)
        assert preview["position"] == manual and preview["before"] is None
    first, second = notice_inventory.inventory(switch, {}, NOW)
    assert (first["position"], first["episode"], first["key"]) == (late, str(episode), "previous")
    assert second == preview
    assert json.loads(json.dumps([first, second])) == list(
        notice_inventory.inventory(switch, {}, NOW + timedelta(seconds=1))
    )
    assert not switch.execute("SELECT FROM planner.health_filed_receipt").fetchall()
    with switch.transaction(force_rollback=True):
        _activate(switch, {})
    assert not switch.execute("SELECT FROM planner.health_filed_receipt").fetchall()
    _activate(switch, {})
    assert delivery.historical(switch, [late, manual]) == {late, manual}
    assert switch.execute("SELECT count(*) FROM events.event").fetchone() == (2,)


def test_cache_and_rollback_keep_unrelated_items_and_late_live_filings(
    switch: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(informs, "NEWEST", 2)
    local = Local(switch)
    user = events.NewEvent(uuid4(), "user_first_sign_in", 1, NOW, "edge", payload={"email": "new@example.com"})
    [unrelated] = events.append(switch, [user])
    with db.session(autocommit=True) as other, other.transaction():
        [live] = events.append(other, [_filed()])
        events.append(switch, [_filed(), _filed(), _filed()])
        assert [item["kind"] for item in informs.gather(local, "pat", NOW)] == ["issue_filed", "issue_filed"]
        _activate(switch, {})
        [item] = informs.gather(local, "pat", NOW)
        assert item["key"] == f"user_first_sign_in:{unrelated}"
        assert informs.mark_read("pat", [item["key"]], NOW) == 1
    informs.forget()
    filing = f"health_issue_filed:{live}"
    assert [item["key"] for item in informs.gather(local, "pat", NOW)] == [filing]
    assert [item["kind"] for item in informs.gather(local, "ana", NOW)] == ["issue_filed", "first_sign_in"]
    _activate(switch, {}, rollback=True)
    assert [item["key"] for item in informs.gather(local, "pat", NOW)] == [filing]
    assert switch.execute("SELECT operator, key FROM planner.inbox_read").fetchall() == [("pat", item["key"])]


def _setup(key: str) -> decisions.Record:
    return decisions.Record(
        key,
        "planner",
        "setup",
        key,
        uuid4(),
        OLD,
        NOW,
        NOW + decisions.MINUTE,
        policy.Decision(1, "active", "failed", NOW, "high"),
        decisions.Step("person", "settings"),
        "high",
        members=(key,),
    )


def test_a_shared_signature_waits_for_the_reviewed_issue_link(switch: psycopg.Connection) -> None:
    first = replace(_setup("a"), signature="old")
    second = replace(_setup("b"), signature="old")
    records = {"a": first, "b": second}
    [position] = events.append(switch, [_filed()])
    with switch.transaction():
        decision_store.generation(switch, lock=True)
        rows = list(notice_inventory.inventory(switch, records, NOW))
        assert rows[0]["key"] == "" and rows[0]["episode"] is None
        switch.execute(
            "INSERT INTO planner.health_repair_issue (ref, generation, scoped_key, episode, revision, policy_version) "
            "VALUES ('part', 'legacy', 'b', %s, 1, 1)",
            (second.episode,),
        )
        notice_inventory.apply(switch, uuid4(), rows, records, NOW, rollback=False)
    assert switch.execute("SELECT position, episode FROM planner.health_filed_receipt").fetchall() == [
        (position, second.episode)
    ]


def test_switch_preserves_the_unread_live_alert_and_retires_only_stale_sends(switch: psycopg.Connection) -> None:
    # The legacy list has no setting to fix. Only the safety alert still applies in both directions.
    live = replace(
        _setup("live"),
        kind="event",
        step=decisions.Step(),
        peak="critical",
        decision=policy.Decision(1, "active", "loss", NOW, "critical"),
    )
    stale = _setup("stale")
    decision_store.save(switch, live, {}, None, live=True)
    decision_store.save(switch, stale, {}, None, live=True)
    switch.execute("UPDATE planner.health_notice SET generation='legacy'")
    switch.execute("UPDATE planner.health_notice SET occurred_at=%s WHERE scoped_key='stale'", (OLD,))
    records = {live.key: live}
    rows = list(notice_inventory.inventory(switch, records, NOW))
    assert len(rows) == 4
    assert sorted(row["reason"] for row in rows) == [
        "historical_alert",
        "historical_change",
        "historical_change",
        "live_alert",
    ]
    _activate(switch, records)
    assert switch.execute("SELECT count(*) FROM planner.health_transition WHERE pending").fetchone() == (0,)
    assert switch.execute(
        "SELECT scoped_key FROM planner.health_notice WHERE suppressed_by IS NOT NULL"
    ).fetchall() == [("stale",)]
    [ana] = informs.health("ana", NOW)
    [pat] = informs.health("pat", NOW)
    assert ana["key"] != pat["key"]
    assert informs.mark_read("ana", [ana["key"]], NOW) == 1
    _activate(switch, records, rollback=True)
    assert informs.health("ana", NOW) == []
    assert informs.health("pat", NOW) == [pat]


def test_a_parallel_setting_request_has_no_live_receipt_after_rollback(switch: psycopg.Connection) -> None:
    setup = _setup("permission")
    records = {setup.key: setup}
    decision_store.save(switch, setup, {}, None, live=True)
    _activate(switch, records)
    [notice] = informs.health("ana", NOW)
    assert notice["what"] == "Check the setting or permission."
    [receipt] = notice_inventory.inventory(switch, records, NOW)
    assert receipt["before"] == "settings" and receipt["after"] is None
    _activate(switch, records, rollback=True)
    assert informs.health("ana", NOW) == []
    assert switch.execute("SELECT suppressed_by IS NOT NULL FROM planner.health_notice").fetchone() == (True,)


def test_rollback_checks_an_unread_repair_against_the_live_legacy_ask(
    switch: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(filing, "mode", lambda config: "ask")
    item = replace(_setup("repair"), kind="defect", step=decisions.Step("person", "file"))
    records = {item.key: item}
    with switch.transaction(force_rollback=True):
        switch.execute("TRUNCATE planner.health_problem CASCADE")
        switch.execute(
            "INSERT INTO planner.health_problem (signature,service,level,message,kind,priority,state,first_seen,last_seen) "
            "VALUES ('repair','planner','ERROR','private','defect','high','suggested',%s,%s)",
            (NOW, NOW),
        )
        decision_store.save(switch, item, {}, None, live=True)
        _activate(switch, records)
        [notice] = delivery.notices(switch, "ana", NOW)
        [receipt] = notice_inventory.inventory(switch, records, NOW)
        assert receipt["before"] == receipt["after"] == "file"
        _activate(switch, records, rollback=True)
        assert delivery.notices(switch, "ana", NOW) == [notice]
        switch.execute("UPDATE planner.health_problem SET applies=false")
        assert delivery.notices(switch, "ana", NOW) == []
        [retired] = notice_inventory.inventory(switch, records, NOW)
        assert retired["before"] is retired["after"] is None
        _activate(switch, records)
        assert delivery.notices(switch, "ana", NOW) == []


def test_a_retired_alert_cannot_return_when_the_action_reappears_in_the_same_episode(
    switch: psycopg.Connection,
) -> None:
    setup = _setup("permission")
    decision_store.save(switch, setup, {}, None, live=True)
    removed = replace(setup, revision=2, step=decisions.Step())
    decision_store.save(switch, removed, {}, setup, live=False)
    _activate(switch, {removed.key: removed})
    decision_store.save(switch, replace(setup, revision=3), {}, removed, live=True)
    assert informs.health("ana", NOW) == []
    later = replace(setup, revision=4, episode=uuid4())
    decision_store.save(switch, later, {}, setup, live=True)
    assert len(informs.health("ana", NOW)) == 1


def test_replay_seeds_a_silent_receipt_but_a_current_block_and_a_new_peak_alert(switch: psycopg.Connection) -> None:
    replay = _setup("permission")
    danger = replace(
        _setup("impact"),
        kind="impact",
        step=decisions.Step(),
        peak="critical",
        blocked=("task",),
        decision=policy.Decision(1, "active", "blocked", NOW, "critical"),
    )
    decision_store.save(switch, replay, {}, None, live=False)
    decision_store.save(switch, danger, {}, None, live=False)
    _activate(switch, {replay.key: replay, danger.key: danger})
    changed = replace(replay, revision=2)
    decision_store.save(switch, changed, {}, replay, live=True)
    [only] = informs.health("pat", NOW)
    assert only["title"] == "System health: critical problem"
    raised = replace(changed, revision=3, peak="critical", decision=danger.decision)
    decision_store.save(switch, raised, {}, changed, live=True)
    items = informs.health("pat", NOW)
    assert len(items) == 3
    assert only in items
    assert len({item["notification_id"] for item in items}) == 3
