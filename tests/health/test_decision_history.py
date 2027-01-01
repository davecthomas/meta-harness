"""A comparison records what would change without giving the trial permission to act."""

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import psycopg
import pytest

from meta_harness import migrations
from meta_harness.events import following
from meta_harness.health import (
    decision_store as store,
    decisions,
    delivery,
    event_checks,
    evidence,
    impact_feed,
    policy,
    presentation,
    report_feed,
    rules,
    service,
    setup_feed,
)
from meta_harness.planner import informs

NOW = datetime(2026, 12, 10, 8, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
HIGH = policy.Decision(1, "active", "block", NOW, "high")
FIRST = decisions.result("k", "planner", "defect", HIGH, None, NOW, NOW + MINUTE, row={}, filing="ask")
CHECK = {"at": NOW.isoformat(), "generation": decisions.GENERATION, "key": "k", "episode": str(FIRST.episode)}
ROW = {
    "state": rules.SUGGESTED,
    "kind": "defect",
    "priority": "high",
    "buttons": ["file_issue"],
    "check": {**CHECK, "verdict": "bug"},
}


@pytest.mark.parametrize(
    ("mode", "changes", "owner", "action"),
    [
        ("automatic", {}, "muxxy", "file"),
        ("off", {}, "muxxy", "recheck"),
        ("ask", {}, "person", "file"),
        ("ask", {"check": {**CHECK, "verdict": "unsure"}}, "muxxy", "recheck"),
        ("ask", {"check": {**CHECK, "verdict": "not_a_bug"}}, "muxxy", "recheck"),
        ("ask", {"check": {**CHECK, "verdict": "bug", "key": "other"}}, "muxxy", "assess"),
        ("automatic", {"check": {**CHECK, "verdict": "bug", "generation": "legacy"}}, "muxxy", "assess"),
        ("automatic", {"check": {**CHECK, "verdict": "bug", "episode": "old"}}, "muxxy", "assess"),
        ("ask", {"check": None}, "muxxy", "assess"),
        ("ask", {"held": "limit"}, "muxxy", "recheck"),
        ("ask", {"issue": {"ref": "VL-1"}}, "muxxy", "follow"),
        ("automatic", {"goal_id": "g-1"}, "muxxy", "follow"),
    ],
)
def test_only_a_current_decision_needing_approval_asks(mode: str, changes: dict, owner: str, action: str) -> None:
    result = decisions.result(
        "k", "planner", "defect", HIGH, None, NOW, NOW + MINUTE, row={**ROW, **changes}, filing=mode, confirmed=True
    )
    assert (result.step.owner, result.step.action) == (owner, action)


@pytest.mark.parametrize(
    ("check", "failure", "expected"),
    [
        (ROW["check"], NOW + MINUTE, "send"),
        (ROW["check"], NOW, "recheck"),
        ({**CHECK, "verdict": "unsure"}, NOW + MINUTE, "recheck"),
        ({**ROW["check"], "key": "other"}, NOW + MINUTE, "recheck"),
    ],
)
def test_send_requires_a_confirmed_defect_and_a_later_failure(check: dict, failure: datetime, expected: str) -> None:
    row = {
        **ROW,
        "check": check,
        "issue": {"ref": "VL-1"},
        "buttons": ["send"],
        "held": "regression",
        "regressed": {"at": NOW.isoformat()},
    }
    result = decisions.result(
        "k",
        "planner",
        "defect",
        replace(HIGH, last_failure=failure),
        FIRST,
        NOW + MINUTE,
        NOW + 2 * MINUTE,
        row=row,
        filing="ask",
        confirmed=True,
    )
    assert result.step.action == expected


def test_an_earlier_verdict_cannot_ask_or_spend_in_a_new_episode(monkeypatch: pytest.MonkeyPatch) -> None:
    ended = replace(HIGH, status="expired", priority=None, reason="quiet", reset=NOW)
    prior = decisions.result("k", "planner", "defect", ended, None, NOW, NOW + MINUTE, row=ROW, filing="ask")
    result = decisions.result(
        "k",
        "planner",
        "defect",
        replace(HIGH, end=NOW + MINUTE),
        prior,
        NOW + MINUTE,
        NOW + 2 * MINUTE,
        row=ROW,
        filing="ask",
        confirmed=True,
    )
    assert result.episode != prior.episode
    assert result.step == decisions.Step("muxxy", "assess", "new_episode")
    assert result.current(NOW + MINUTE) == result
    overdue = result.current(NOW + 2 * MINUTE)
    assert overdue.step == decisions.Step() and overdue.decision.reason == "overdue"
    monkeypatch.setattr(following, "hears", lambda: False)
    assert result.current(NOW + MINUTE).decision.reason == "not_heard"


def test_a_decision_whose_evidence_has_no_deadline_stands_until_something_changes() -> None:
    lasting = decisions.result("k", "planner", "defect", HIGH, None, NOW, policy.NO_DEADLINE, row=ROW, filing="ask")
    assert lasting.current(NOW + 365 * rules.DAY) == lasting


def test_a_critical_block_survives_dismissal_but_does_not_ask_for_a_decision() -> None:
    result = decisions.result(
        "k",
        "tasks",
        "impact",
        replace(HIGH, priority="critical"),
        None,
        NOW,
        NOW + MINUTE,
        row={**ROW, "state": rules.DISMISSED, "dismissed": {"until": None}},
        filing="ask",
    )
    assert result.peak == "critical" and result.dismissed and result.step == decisions.Step()


def test_permission_groups_exclude_expired_members_and_invalidate_only_changed_selections() -> None:
    first = decisions.result(
        "a",
        "planner",
        "setup",
        HIGH,
        None,
        NOW,
        NOW + MINUTE,
        row={},
        filing="off",
        fix_at="github_app:actions=write",
        confirmed=True,
    )
    second = replace(first, key="b")
    a, b = decisions.grouped({"a": first, "b": second}, {})
    assert a.members == b.members == ("a", "b") and a.step.owner == "person"
    same, _ = decisions.grouped({"a": replace(a, evaluated_at=NOW + MINUTE), "b": b}, {"a": a, "b": b})
    assert same.revision == a.revision
    alone, _ = decisions.grouped({"a": a, "b": replace(b, decision=replace(HIGH, status="expired"))}, {"a": a, "b": b})
    assert alone.members == ("a",) and alone.revision == 2


def test_a_second_scope_revokes_signature_wide_actions_until_the_selection_covers_both() -> None:
    first = decisions.result(
        "k", "planner", "defect", HIGH, None, NOW, NOW + MINUTE, row=ROW, signature="sig", filing="ask", confirmed=True
    )
    [single] = decisions.grouped({"k": first}, {})
    assert single.step.action == "file"
    second = replace(first, key="worker:sig", source="worker")
    planner, worker = decisions.grouped({"k": first, second.key: second}, {"k": single})
    assert planner.revision > single.revision
    assert planner.ambiguous and worker.ambiguous
    assert planner.step.action == worker.step.action == "recheck"
    assert presentation.project(planner, [planner], ROW)["buttons"] == ["open_logs"]


def test_a_complete_permission_group_can_still_change_a_shared_signature() -> None:
    permission = decisions.result(
        "a",
        "planner",
        "setup",
        HIGH,
        None,
        NOW,
        NOW + MINUTE,
        row={},
        signature="sig",
        filing="off",
        fix_at="github_app:actions=write",
        confirmed=True,
    )
    group = decisions.grouped({"a": permission, "b": replace(permission, key="b", source="worker")}, {})
    assert group[0].members == ("a", "b")
    assert "kind" in presentation.project(group[0], group, ROW)["buttons"]
    a, b = group
    dismissed = decisions.grouped(
        {
            "a": replace(a, dismissed=True, step=decisions.Step()),
            "b": replace(b, dismissed=True, step=decisions.Step()),
        },
        {"a": a, "b": b},
    )
    undo = presentation.project(dismissed[0], dismissed, {**ROW, "buttons": ["undismiss"]})
    assert "undismiss" in undo["buttons"] and len(undo["selection"]) == 2


@pytest.fixture
def trial(conn: psycopg.Connection) -> Iterator[psycopg.Connection]:
    migrations.apply(conn)
    conn.execute(
        "TRUNCATE planner.health_decision, planner.health_transition, planner.health_owner_snapshot, planner.health_notice"
    )
    conn.execute("UPDATE planner.health_generation SET live='legacy', completed_at=NULL, complete_since=NULL")
    try:
        yield conn
    finally:
        conn.execute("UPDATE planner.health_generation SET live='legacy', completed_at=NULL, complete_since=NULL")
        conn.execute("TRUNCATE planner.health_decision, planner.health_transition, planner.health_notice")
        conn.execute("DELETE FROM planner.inbox_read WHERE key LIKE 'health:%'")


@pytest.mark.db
def test_a_failed_read_or_late_reply_does_not_release_a_task(trial: psycopg.Connection) -> None:
    facts = [{"task_id": "t-1", "revision": 4}]
    store.snapshot(trial, "tasks", NOW, facts)
    store.snapshot(trial, "tasks", NOW + MINUTE, None)
    store.snapshot(trial, "tasks", NOW - MINUTE, [])
    assert store.owner(trial, "tasks", NOW + MINUTE) == (None, facts)
    store.snapshot(trial, "tasks", NOW + 2 * MINUTE, [])
    assert store.owner(trial, "tasks", NOW + 2 * MINUTE) == (NOW + 2 * MINUTE, [])


@pytest.mark.db
def test_replay_survives_restart_and_never_queues_an_action(trial: psycopg.Connection) -> None:
    answer = decisions.result(
        "k", "planner", "defect", HIGH, None, NOW, NOW + MINUTE, row=ROW, filing="ask", confirmed=True
    )
    with trial.transaction():
        generation = store.generation(trial, lock=True)
        store.save(trial, answer, {"cursor": 7}, None, live=generation.live == decisions.GENERATION)
        store.finish(trial, NOW, NOW, True, True)
    assert store.load(trial) == {"k": answer}
    store.save(trial, answer, {"cursor": 7}, None, live=False)
    assert trial.execute("SELECT owner, action, pending FROM planner.health_transition").fetchall() == [
        ("person", "file", False)
    ]
    store.finish(trial, NOW + MINUTE, NOW, True, True)
    assert store.generation(trial).complete_since == NOW
    store.finish(trial, NOW + rules.DAY, NOW, True, True, NOW + 2 * rules.DAY)
    kept = store.generation(trial)
    assert kept.complete_since == NOW, "a pass runs when something changed, so a gap between two says nothing"
    assert kept.next_at == NOW + 2 * rules.DAY
    store.finish(trial, NOW + 3 * rules.DAY, NOW, False, False)
    assert (kept := store.generation(trial)).complete_since is None and kept.next_at is None


@pytest.mark.db
def test_a_lost_acknowledgement_resends_the_same_event_only_while_live(trial: psycopg.Connection) -> None:
    events = Mock()
    events.append.side_effect = [TimeoutError, [], [31]]
    item = decisions.result("k", "worker", "defect", HIGH, None, NOW, NOW + MINUTE, row={}, filing="off")
    store.save(trial, item, {}, None, live=True)
    delivery.publish(events)
    events.append.assert_not_called()
    trial.execute("UPDATE planner.health_generation SET live=%s,completed_at=%s", (decisions.GENERATION, NOW))
    # An answer that does not name the event's position says nothing about it.
    for lost in (TimeoutError, delivery.NotKept):
        with pytest.raises(lost):
            delivery.publish(events)
    delivery.publish(events)
    delivery.publish(events)
    sent = [call.args[0][0] for call in events.append.call_args_list]
    assert [event["event_type"] for event in sent] == ["health_problem_changed"] * 3
    assert len({event["event_id"] for event in sent}) == 1
    assert trial.execute("SELECT pending FROM planner.health_transition").fetchall() == [(False,)]


@pytest.mark.db
def test_one_safety_notice_per_recipient_survives_a_dismissal_but_not_recovery(trial: psycopg.Connection) -> None:
    critical = replace(HIGH, priority="critical")
    item = decisions.result(
        "k", "planner", "impact", critical, None, NOW, NOW + MINUTE, row={"state": rules.DISMISSED}, filing="off"
    )
    trial.execute("UPDATE planner.health_generation SET live=%s,completed_at=%s", (decisions.GENERATION, NOW))
    store.save(trial, item, {}, None, live=True)
    [ana] = informs.health("ana", NOW)
    [pat] = informs.health("pat", NOW)
    assert ana["notification_id"] != pat["notification_id"]
    assert informs.mark_read("ana", [ana["key"]], NOW) == 1
    changed = replace(item, revision=2, blocked=("t-1", "t-2", "t-3"))
    store.save(trial, changed, {}, item, live=True)
    assert informs.health("ana", NOW) == []
    assert informs.health("pat", NOW) == [pat]
    assert informs.health("pat", NOW + MINUTE) == []
    closed = replace(changed, revision=3, decision=replace(critical, status="expired", priority=None))
    store.save(trial, closed, {}, changed, live=True)
    assert informs.health("pat", NOW) == []


@pytest.mark.db
def test_regrouping_a_permission_does_not_notify_again(trial: psycopg.Connection) -> None:
    trial.execute("UPDATE planner.health_generation SET live=%s,completed_at=%s", (decisions.GENERATION, NOW))
    b = decisions.result(
        "b",
        "planner",
        "setup",
        HIGH,
        None,
        NOW,
        NOW + MINUTE,
        row={},
        filing="off",
        fix_at="github_app:actions=write",
        confirmed=True,
    )
    [first] = decisions.grouped({"b": b}, {})
    store.save(trial, first, {}, None, live=True)
    [original] = delivery.notices(trial, "ana", NOW)
    a = decisions.result(
        "a", "worker", "setup", HIGH, None, NOW, NOW + MINUTE, row={}, filing="off", fix_at=b.fix_at, confirmed=True
    )
    lead, other = decisions.grouped({"a": a, "b": b}, {"b": first})
    store.save(trial, lead, {}, None, live=True)
    store.save(trial, other, {}, first, live=True)
    assert delivery.notices(trial, "ana", NOW) == [original]
    recovered = replace(lead, decision=replace(HIGH, status="expired"), step=decisions.Step())
    gone, remaining = decisions.grouped({"a": recovered, "b": other}, {"a": lead, "b": other})
    store.save(trial, gone, {}, lead, live=True)
    store.save(trial, remaining, {}, other, live=True)
    assert remaining.members == ("b",)
    assert delivery.notices(trial, "ana", NOW) == [original]
    assert trial.execute("SELECT count(*) FROM planner.health_notice").fetchone() == (1,)


def test_releasing_one_operation_keeps_every_task_blocked_by_another() -> None:
    key = "worker:timeout"
    link = {
        "attempt": 1,
        "revision": 2,
        "cause": "TimeoutError",
        "blocked_at": NOW,
        "scoped_key": key,
        "failure_id": "execution:1",
    }
    a, b, c = impact_feed.BLOCKS.validate_python(
        [{**link, "task_id": "a"}, {**link, "task_id": "b"}, {**link, "task_id": "c", "failure_id": "execution:2"}]
    )
    failures = (policy.Occurrence(NOW, "execution:1"), policy.Occurrence(NOW, "execution:2"))
    facts = policy.SignalEvidence("defect", NOW, NOW - rules.DAY, NOW + MINUTE, failures)
    original = service.Signal("worker", facts)
    signals = {key: original}
    evidence._impact(signals, [a, b, c], NOW, NOW, {})
    inputs = service.Inputs(signals, {}, NOW, True, True)
    prior = {r.key: r for r in service.evaluate(inputs, {}, rules.Lines(), "ask", NOW)}
    assert prior[key].decision.priority == "critical"

    later = {key: original}
    evidence._impact(later, [a, b], NOW, NOW, prior)
    current = {r.key: r for r in service.evaluate(replace(inputs, signals=later), prior, rules.Lines(), "ask", NOW)}
    assert current[key].blocked == ("a", "b")
    assert current[key].decision.priority == "high"
    assert later[key].evidence.failures == (replace(failures[0], units=("a", "b")), failures[1])
    assert later[key].evidence.passed is None


def test_three_hours_of_unnamed_batches_open_a_defect_without_asking_a_person() -> None:
    last = report_feed.Report("planner:sig", "sig", "planner", rules.DEFECT, NOW, None, None)
    batches = [replace(last, at=NOW - 240 * MINUTE), replace(last, at=NOW - 120 * MINUTE), last]
    coverage = {"planner": report_feed.Coverage(NOW - rules.DAY, NOW, True)}
    signals = evidence._reports(batches, coverage, {}, (), NOW, {}, {})
    inputs = service.Inputs(signals, {}, NOW, True, True)
    results = {item.key: item for item in service.evaluate(inputs, {}, rules.Lines(), "ask", NOW)}
    item = results[last.key]
    assert item.decision.status == "active" and item.decision.priority == rules.NORMAL
    assert item.step.owner != "person"


@pytest.mark.parametrize(("complete", "status"), [(True, "expired"), (False, "unknown")])
def test_a_quiet_legacy_issue_needs_coverage_and_never_loses_its_link(complete: bool, status: str) -> None:
    row = {
        "service": "planner",
        "signature": "sig",
        "kind": rules.DEFECT,
        "state": rules.FILED,
        "priority": rules.HIGH,
        "last_seen": (NOW - 12 * rules.DAY).isoformat(),
        "issue": {"ref": "VL-12"},
    }
    rows = {"sig": row}
    coverage = {"planner": report_feed.Coverage(NOW - 7 * rules.DAY, NOW, complete)}
    signals = evidence._reports([], coverage, {}, (), NOW, {}, rows)
    inputs = service.Inputs(signals, rows, NOW, True, complete)
    results = {item.key: item for item in service.evaluate(inputs, {}, rules.Lines(), "automatic", NOW)}
    item = results["planner:sig"]
    assert item.decision.status == status and item.issue == "VL-12"
    assert item.step == decisions.Step()
    assert signals[item.key].evidence.failures == (policy.Occurrence(NOW - 12 * rules.DAY),)


def test_an_unmatched_legacy_log_inside_the_measured_window_cannot_supply_a_new_failure() -> None:
    row = {"service": "planner", "kind": rules.DEFECT, "last_seen": (NOW - MINUTE).isoformat()}
    coverage = {"planner": report_feed.Coverage(NOW - MINUTE, NOW, True)}
    signals = evidence._reports([], coverage, {}, (), NOW, {}, {"sig": row})
    assert "planner:sig" not in signals


def test_a_direct_check_can_open_and_clear_a_setup_problem_without_a_log() -> None:
    row = {
        "service": "planner",
        "signature": "sig",
        "kind": rules.SETUP,
        "fix_at": "github_app:actions=write",
        "state": rules.SEEN,
        "priority": rules.NORMAL,
    }
    rows = {"sig": row}
    target = setup_feed.Target("planner", "sig", "github_app:actions=write")
    failed = setup_feed.Result(NOW, False, NOW + MINUTE)
    signals = evidence._reports([], {}, {target: failed}, (), NOW, {}, rows)
    inputs = service.Inputs(signals, rows, None, False, False)
    [active] = service.evaluate(inputs, {}, rules.Lines(), "off", NOW)
    assert active.step == decisions.Step("person", "settings", "permission_or_setting")
    prior = {active.key: active}
    passed = setup_feed.Result(NOW + MINUTE, True, NOW + 2 * MINUTE)
    updated = evidence._reports([], {}, {target: passed}, (), NOW + MINUTE, prior, rows)
    [cleared] = service.evaluate(replace(inputs, signals=updated), prior, rules.Lines(), "off", NOW + MINUTE)
    assert cleared.decision.status == "expired" and cleared.step == decisions.Step()


@pytest.mark.parametrize(
    ("service_name", "setting", "passed"),
    [("tasks", "environment:A", True), ("planner", "environment:B", False)],
)
def test_a_check_for_another_service_or_setting_cannot_decide_a_setup_problem(
    service_name: str, setting: str, passed: bool
) -> None:
    report = report_feed.Report(
        "planner:environment:A", "sig", "planner", rules.SETUP, NOW - MINUTE, None, "environment:A"
    )
    rows = {
        "sig": {
            "service": service_name,
            "signature": "sig",
            "kind": rules.SETUP,
            "fix_at": setting,
            "state": rules.SEEN,
            "priority": rules.NORMAL,
        }
    }
    coverage = {"planner": report_feed.Coverage(NOW - rules.DAY, NOW, True)}
    checks = {setup_feed.Target(service_name, "sig", setting): setup_feed.Result(NOW, passed, NOW + MINUTE)}
    signals = evidence._reports([report], coverage, checks, (), NOW, {}, rows)
    inputs = service.Inputs(signals, rows, NOW, True, True)
    decisions_by_key = {item.key: item for item in service.evaluate(inputs, {}, rules.Lines(), "ask", NOW)}
    item = decisions_by_key[report.key]
    assert item.decision.status == "unknown" and item.step == decisions.Step()


@pytest.mark.db
def test_events_uses_the_live_loss_decision_even_when_the_original_log_is_gone(trial: psycopg.Connection) -> None:
    loss = decisions.result(
        "loss:planner",
        "planner",
        "event",
        replace(HIGH, reason="loss", priority="critical"),
        None,
        NOW,
        NOW + MINUTE,
        row={},
        filing="off",
    )
    store.save(trial, loss, {}, None, live=False)
    trial.execute("UPDATE planner.health_generation SET live=%s,completed_at=%s", (decisions.GENERATION, NOW))
    assert event_checks.read(trial, NOW)["loss"]["good"] is False
    assert event_checks.read(trial, NOW + MINUTE)["loss"]["good"] is None


@pytest.mark.db
def test_preview_replays_the_same_failures_without_changing_the_decision(trial: psycopg.Connection) -> None:
    evidence = policy.SignalEvidence(
        "defect",
        NOW,
        NOW - rules.DAY,
        NOW + MINUTE,
        (policy.Occurrence(NOW - MINUTE, "a"), policy.Occurrence(NOW, "b")),
    )
    inputs = service.Inputs({"k": service.Signal("planner", evidence, "sig")}, {}, NOW, True, True)
    service.commit(trial, store.generation(trial), inputs, {}, rules.Lines(), "off", NOW)
    saved = store.load(trial)
    assert saved["k"].decision.priority == "normal"
    assert delivery.notices(trial, "ana", NOW) == []
    assert trial.execute("SELECT pending FROM planner.health_transition").fetchall() == [(False,)]
    trial.execute("UPDATE planner.health_generation SET live=%s", (decisions.GENERATION,))
    assert presentation.preview(trial, rules.Lines(), NOW)["high"] == []
    [high] = presentation.preview(trial, rules.Lines(per_day=2), NOW)["high"]
    assert high["signature"] == "sig" and not high["high_now"]
    assert store.load(trial) == saved


@pytest.mark.db
def test_the_real_pass_records_missing_inputs_without_changing_the_live_list(trial: psycopg.Connection) -> None:
    service.turn()
    assert store.generation(trial).live == "legacy"
    assert store.generation(trial).complete_since is None
    assert store.load(trial)["monitor:tasks:impact"].decision.priority == "high"
    assert trial.execute("SELECT count(*) FROM planner.health_transition WHERE pending").fetchone() == (0,)
