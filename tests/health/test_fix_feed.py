"""A deployed repair can be compared in the trial, but only linked work can use the live result."""

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb

from meta_harness import migrations
from meta_harness.health import decision_store, decisions, dispatch, fix_feed, policy, rules, selection, service, store
from meta_harness.health.deploys import Window
from meta_harness.health.latency import Minute

pytestmark = pytest.mark.db
DEPLOYED = datetime(2026, 12, 10, tzinfo=UTC)
DAY = timedelta(days=1)
MINUTE = timedelta(minutes=1)
NOW = DEPLOYED + DAY
SHA = "a" * 40
KEY = "planner:sig"
ISSUE = "jira:VL-1"
SIGNAL = service.Signal("planner", policy.SignalEvidence("defect", NOW, NOW - 7 * DAY, NOW + MINUTE), "sig")


@pytest.fixture
def trial(conn: psycopg.Connection) -> Iterator[psycopg.Connection]:
    migrations.apply(conn)
    with conn.transaction(force_rollback=True):
        conn.execute(
            "TRUNCATE planner.health_verification, planner.health_deploy, planner.health_problem, planner.health_report, "
            "planner.health_decision, planner.health_transition, planner.health_notice, planner.health_repair_task, "
            "planner.health_repair_issue, planner.health_start, planner.health_sighting"
        )
        conn.execute("UPDATE planner.health_generation SET live='legacy', completed_at=NULL, delivery_ok=false")
        conn.execute(
            "INSERT INTO planner.health_problem (signature, service, logger, level, message, kind, priority, state, "
            "first_seen, last_seen, issue_ref, fix_sha, fix_task_id, fix_merged_at, deploy_check, deployed_at) "
            "VALUES ('sig', 'planner', 'meta_harness.planner', 'ERROR', 'failed', 'defect', 'high', %s, %s, %s, "
            "%s, %s, 't-1', %s, 'Deploy', %s)",
            (rules.FIX_MERGED, DEPLOYED - DAY, DEPLOYED - DAY, ISSUE, SHA, DEPLOYED - MINUTE, DEPLOYED),
        )
        yield conn


@pytest.fixture
def inputs(trial: psycopg.Connection) -> service.Inputs:
    return service.Inputs({KEY: SIGNAL}, {"sig": store.one(trial, "sig", NOW)}, NOW, True, True)


@pytest.fixture
def item(inputs: service.Inputs) -> decisions.Record:
    return decisions.result(
        KEY,
        "planner",
        "defect",
        policy.Decision(1, "expired", "quiet", NOW),
        None,
        NOW,
        NOW + MINUTE,
        row=inputs.rows["sig"],
        filing="off",
        signature="sig",
    )


def test_trial_checkpoint_does_not_close_the_issue_or_change_the_live_problem(
    trial: psycopg.Connection, inputs: service.Inputs, item: decisions.Record
) -> None:
    raw = inputs.rows["sig"]["row"]
    clock = fix_feed.observe(trial, inputs, [item], NOW)[KEY]
    assert clock.verified and clock.quiet_only and clock.credited == DAY
    assert fix_feed.observe(trial, inputs, [item], NOW)[KEY] == clock
    assert trial.execute("SELECT generation, scoped_key FROM planner.health_verification").fetchall() == [
        (decisions.GENERATION, KEY)
    ]
    assert store.one(trial, "sig", NOW)["row"] == raw
    assert not trial.execute("SELECT FROM planner.health_notice").fetchall()
    assert not trial.execute("SELECT FROM planner.health_transition").fetchall()
    assert fix_feed.gate(trial, raw, NOW) == "legacy"


def test_a_delayed_log_corrects_the_stored_checkpoint_once(
    trial: psycopg.Connection, inputs: service.Inputs, item: decisions.Record
) -> None:
    hour = timedelta(hours=1)
    early = NOW - hour
    inputs.signals[KEY] = replace(SIGNAL, evidence=replace(SIGNAL.evidence, end=early))
    first = fix_feed.observe(trial, replace(inputs, reader_at=early), [item], early)[KEY]
    assert first.credited == 23 * hour
    later = NOW + hour
    failure = policy.Occurrence(NOW - 2 * hour)
    facts = replace(SIGNAL.evidence, end=later, valid_until=later + MINUTE, failures=(failure,))
    inputs.signals[KEY] = replace(SIGNAL, evidence=facts)
    current = replace(inputs, reader_at=later)
    replayed = fix_feed.observe(trial, current, [item], later)[KEY]
    assert replayed.credited == 3 * hour and not replayed.verified
    assert fix_feed.observe(trial, current, [item], later)[KEY] == replayed


def test_decision_commit_records_the_clock_even_when_the_symptom_expires(
    trial: psycopg.Connection, inputs: service.Inputs
) -> None:
    history = (policy.Occurrence(DEPLOYED - DAY, "request"),)
    inputs.signals[KEY] = replace(SIGNAL, evidence=replace(SIGNAL.evidence, failures=history))
    generation = decision_store.generation(trial, lock=True)
    service.commit(trial, generation, inputs, {}, rules.Lines(), "off", NOW)
    assert decision_store.load(trial)[KEY].decision.status == "expired"
    assert trial.execute("SELECT checkpoint->>'reason' FROM planner.health_verification").fetchall() == [
        ("quiet_only",)
    ]
    assert not trial.execute("SELECT FROM planner.health_transition WHERE pending").fetchall()


def test_a_provisional_request_error_vetoes_verification_without_resetting_the_settled_clock(
    trial: psycopg.Connection, inputs: service.Inputs, item: decisions.Record
) -> None:
    later = NOW + 2 * MINUTE
    facts = replace(
        SIGNAL.evidence,
        end=later,
        valid_until=later + MINUTE,
        quiet_through=NOW,
        failures=(policy.Occurrence(NOW + MINUTE, "request"),),
    )
    inputs.signals[KEY] = replace(SIGNAL, evidence=facts)
    clock = fix_feed.observe(trial, replace(inputs, reader_at=later), [item], later)[KEY]
    assert clock.through == NOW and clock.reason == "provisional" and not clock.verified
    assert clock.reset_at == DEPLOYED


@pytest.mark.parametrize(
    "change",
    [
        {"assumed": True},
        {"deploy_check": ""},
        {"deploy_note": "The code host gave no completion time."},
        {"merged_at": None},
        {"deployed_at": None},
        {"deployed_at": (DEPLOYED - DAY).isoformat()},
        {"deployed_at": (NOW + MINUTE).isoformat()},
    ],
)
def test_no_clock_without_a_confirmed_deploy_of_this_merge(
    trial: psycopg.Connection, inputs: service.Inputs, item: decisions.Record, change: dict[str, Any]
) -> None:
    inputs.rows["sig"]["fix"].update(change)
    assert fix_feed.observe(trial, inputs, [item], NOW) == {}
    assert not trial.execute("SELECT FROM planner.health_verification").fetchall()


def test_an_ambiguous_signature_is_not_a_work_link(
    trial: psycopg.Connection, inputs: service.Inputs, item: decisions.Record
) -> None:
    other = replace(item, key="tasks:sig", source="tasks")
    assert fix_feed.observe(trial, inputs, [item, other], NOW) == {}
    assert fix_feed.observe(trial, inputs, [replace(item, issue="jira:VL-2")], NOW) == {}


def test_the_source_history_not_legacy_verification_sets_the_longest_gap_and_reset(
    trial: psycopg.Connection, inputs: service.Inputs, item: decisions.Record
) -> None:
    last = DEPLOYED + 5 * MINUTE
    facts = replace(
        SIGNAL.evidence,
        failures=(
            policy.Occurrence(DEPLOYED - 3 * DAY),
            policy.Occurrence(DEPLOYED - DAY),
            policy.Occurrence(last, "operation"),
            policy.Occurrence(last + MINUTE, "operation"),
            policy.Occurrence(last + 3 * MINUTE),
        ),
        fixed_at=NOW,
        excluded=(Window(last + 2 * MINUTE, last + 4 * MINUTE),),
    )
    inputs.signals[KEY] = replace(SIGNAL, evidence=facts)
    clock = fix_feed.observe(trial, inputs, [item], NOW)[KEY]
    assert clock.longest_gap == 2 * DAY and clock.reset_at == last
    assert clock.credited == DAY - 7 * MINUTE and not clock.verified


def test_an_operation_cannot_verify_on_a_quiet_log_or_an_earlier_test(
    trial: psycopg.Connection, inputs: service.Inputs, item: decisions.Record
) -> None:
    key = "planner:operation"
    operation = replace(item, key=key)
    inputs.signals[key] = replace(SIGNAL, evidence=replace(SIGNAL.evidence, checked_at=DEPLOYED, passed=True))
    waiting = fix_feed.observe(trial, inputs, [operation], NOW)[key]
    assert waiting.reason == "test"
    later = NOW + MINUTE
    facts = replace(SIGNAL.evidence, end=later, valid_until=later + MINUTE, checked_at=later, passed=True)
    inputs.signals[key] = replace(SIGNAL, evidence=facts)
    tested = fix_feed.observe(trial, replace(inputs, reader_at=later), [operation], later)[key]
    assert tested.verified and not tested.quiet_only and tested.passed_at == later


@pytest.mark.parametrize("kind", ["setup", "outage", "scheduled"])
def test_a_job_or_direct_check_needs_a_result_after_the_deploy(
    trial: psycopg.Connection, inputs: service.Inputs, item: decisions.Record, kind: str
) -> None:
    record = replace(item, kind=kind)
    previous = replace(SIGNAL.evidence, kind=kind, passed=True, checked_at=DEPLOYED - MINUTE)
    inputs.signals[KEY] = replace(SIGNAL, evidence=previous)
    assert fix_feed.observe(trial, inputs, [record], NOW)[KEY].reason == "test"
    later = NOW + MINUTE
    passed = replace(previous, end=later, checked_at=later, valid_until=later + MINUTE)
    inputs.signals[KEY] = replace(SIGNAL, evidence=passed)
    assert fix_feed.observe(trial, inputs, [record], later)[KEY].reason == "tested"


def test_a_missing_owner_pauses_and_replay_credits_the_time_once(
    trial: psycopg.Connection, inputs: service.Inputs, item: decisions.Record
) -> None:
    gap = replace(inputs, complete=False)
    assert fix_feed.observe(trial, gap, [item], NOW)[KEY].through == DEPLOYED
    assert fix_feed.observe(trial, inputs, [item], NOW)[KEY].credited == DAY
    assert fix_feed.observe(trial, replace(inputs, signals={}), [item], NOW)[KEY].reason == "coverage"
    assert fix_feed.observe(trial, inputs, [item], NOW)[KEY].credited == DAY


def test_a_passing_check_cannot_hide_a_missing_source(
    trial: psycopg.Connection, inputs: service.Inputs, item: decisions.Record
) -> None:
    inputs.signals[KEY] = replace(SIGNAL, evidence=replace(SIGNAL.evidence, checked_at=NOW, passed=True))
    inputs.signals["monitor:planner"] = service.Signal(
        "planner", policy.SignalEvidence("monitoring", NOW, NOW, NOW + MINUTE, checked_at=NOW, passed=False)
    )
    assert fix_feed.observe(trial, inputs, [item], NOW)[KEY].reason == "coverage"


def test_reconciled_event_loss_restarts_the_affected_source(
    trial: psycopg.Connection, inputs: service.Inputs, item: decisions.Record
) -> None:
    lost = DEPLOYED + MINUTE
    inputs.signals["loss:planner"] = service.Signal(
        "planner", policy.SignalEvidence("event", NOW, lost, NOW + MINUTE, checked_at=NOW, passed=True)
    )
    clock = fix_feed.observe(trial, inputs, [item], NOW)[KEY]
    assert clock.reset_at == lost and clock.credited == DAY - MINUTE and not clock.verified


def test_an_already_received_report_beyond_the_settled_frontier_vetoes_a_quiet_day(
    trial: psycopg.Connection, inputs: service.Inputs, item: decisions.Record
) -> None:
    later = NOW + timedelta(seconds=1)
    trial.execute(
        "INSERT INTO planner.health_report (position, observation_id, source_id, scoped_key, signature, kind, "
        "first_at, last_at, occurrences, eligible, monitoring, reported_at, received_at) VALUES "
        "(1, gen_random_uuid(), 'planner', %s, 'sig', 'defect', %s, %s, 1, true, false, %s, %s)",
        (KEY, later, later, later, later),
    )
    clock = fix_feed.observe(trial, inputs, [item], later)[KEY]
    assert clock.reason == "provisional" and clock.credited == DAY


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"loss": True}, "loss"),
        ({"blocked": ("t-2",)}, "blocked"),
        ({"valid_until": NOW}, "coverage"),
        ({"since": DEPLOYED + MINUTE}, "coverage"),
        ({"missed": 1}, "coverage"),
    ],
)
def test_no_verification_without_covered_time_and_release(
    trial: psycopg.Connection, inputs: service.Inputs, item: decisions.Record, change: dict[str, Any], reason: str
) -> None:
    inputs.signals[KEY] = replace(SIGNAL, evidence=replace(SIGNAL.evidence, **change))
    assert fix_feed.observe(trial, inputs, [item], NOW)[KEY].reason == reason


def test_a_later_release_needs_proof_that_it_contains_the_merge(
    trial: psycopg.Connection, inputs: service.Inputs, item: decisions.Record
) -> None:
    trial.execute("UPDATE planner.health_problem SET fix_repo='o/muxxy'")
    trial.execute(
        "INSERT INTO planner.health_deploy (deploy_id, commit, started_at, ended_at, outcome) "
        "VALUES ('another', %s, %s, %s, 'updated')",
        ("b" * 40, DEPLOYED + MINUTE, DEPLOYED + 2 * MINUTE),
    )
    trial.execute("UPDATE planner.health_deploy SET fix_checks=%s", (Jsonb({f"o/other:{SHA}": True}),))
    assert fix_feed.observe(trial, inputs, [item], NOW)[KEY].reason == "coverage"
    trial.execute("UPDATE planner.health_deploy SET fix_checks=%s", (Jsonb({f"o/muxxy:{SHA}": True}),))
    assert fix_feed.observe(trial, inputs, [item], NOW)[KEY].verified


def test_route_uses_only_the_matched_settled_path_and_a_newer_failure_vetoes_it(
    trial: psycopg.Connection, inputs: service.Inputs, item: decisions.Record
) -> None:
    path = "/v1/tasks"
    route = replace(item, key=f"GET {path}", source="edge", kind="latency")
    minute = Minute(NOW - MINUTE, 10, key=path)
    settled = policy.RouteEvidence((minute,), DEPLOYED, NOW, NOW + 2 * MINUTE, True, True)
    recent = replace(settled, settled=False, end=NOW + MINUTE, minutes=(minute, Minute(NOW, 0, failures=1, key=path)))
    inputs.route_signatures[path] = "sig"
    inputs.routes[path] = (recent, settled)
    held = fix_feed.observe(trial, inputs, [route], NOW + MINUTE)[route.key]
    assert held.reason == "provisional" and held.through == NOW
    inputs.routes[path] = (replace(recent, minutes=(minute,)), settled)
    tested = fix_feed.observe(trial, inputs, [route], NOW + MINUTE)[route.key]
    assert tested.verified and tested.passed_at == NOW


def test_live_gate_requires_a_linked_task_and_fresh_decision_for_the_exact_deployment(
    trial: psycopg.Connection, inputs: service.Inputs, item: decisions.Record
) -> None:
    raw = inputs.rows["sig"]["row"]
    trial.execute("UPDATE planner.health_generation SET live=%s", (decisions.GENERATION,))
    decision_store.save(trial, item, {}, None, live=True)
    decision_store.finish(trial, NOW, NOW, True, True)
    dispatch.attach_issue(trial, item, ISSUE)
    assert fix_feed.observe(trial, inputs, [item], NOW) == {}
    assert fix_feed.gate(trial, raw, NOW) == "wait"
    dispatch.attach_issue(trial, item, "jira:VL-2")
    dispatch.attach_task(trial, "t-1", ["jira:VL-2"])
    assert fix_feed.observe(trial, inputs, [item], NOW)[KEY].verified
    assert fix_feed.gate(trial, raw, NOW) == "verify"
    assert fix_feed.gate(trial, raw, NOW + MINUTE) == "wait"
    assert fix_feed.gate(trial, {**raw, "fix_sha": "another"}, NOW) == "wait"


def test_current_regression_requires_a_new_matching_bug_verdict(
    trial: psycopg.Connection, inputs: service.Inputs, item: decisions.Record
) -> None:
    raw = inputs.rows["sig"]["row"]
    active = replace(item, decision=policy.Decision(1, "active", "repeated", NOW, "high"))
    trial.execute("UPDATE planner.health_generation SET live=%s", (decisions.GENERATION,))
    decision_store.save(trial, active, {}, None, live=True)
    decision_store.finish(trial, NOW, NOW, True, True)
    dispatch.attach_issue(trial, active, ISSUE)
    dispatch.attach_task(trial, "t-1", [ISSUE])
    failures = (policy.Occurrence(NOW - MINUTE, "one"), policy.Occurrence(NOW, "two"))
    inputs.signals[KEY] = replace(SIGNAL, evidence=replace(SIGNAL.evidence, failures=failures))
    assert fix_feed.observe(trial, inputs, [active], NOW)[KEY].regression
    verdict = {**selection.member(active).model_dump(mode="json"), "verdict": "bug", "at": DEPLOYED.isoformat()}
    trial.execute("UPDATE planner.health_problem SET assessment=%s", (Jsonb(verdict),))
    assert fix_feed.gate(trial, raw, NOW) == "wait"
    trial.execute("UPDATE planner.health_problem SET assessment=%s", (Jsonb({**verdict, "at": NOW.isoformat()}),))
    assert fix_feed.gate(trial, raw, NOW) == "regress"
