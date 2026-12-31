# ruff: noqa: F811 - imported fixture
"""The legacy evaluator can check and file between two observations of the trial."""

from dataclasses import replace
from datetime import timedelta
from unittest.mock import Mock
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

from meta_harness.health import (
    ask_audit,
    authorization,
    comparison,
    decision_store,
    decisions,
    filing,
    model_permission,
    store,
)

from .test_comparison import EMPTY, EXPIRED, FIRST, FOUND, ITEM, MINUTE, NOW, ROW, trial  # noqa: F401

pytestmark = pytest.mark.db
CHECK = {"at": NOW.isoformat(), "verdict": "bug"}
LEGACY = {**ROW, "check": CHECK}
ASSESS = decisions.result(
    ITEM.key,
    ITEM.source,
    ITEM.kind,
    ITEM.decision,
    FIRST,
    NOW,
    NOW + MINUTE,
    row=LEGACY,
    filing="ask",
    signature=ITEM.signature,
    confirmed=True,
)


def test_the_trial_counts_an_unambiguous_legacy_approval_without_authorizing_work(trial: psycopg.Connection) -> None:
    decision_store.save(trial, ASSESS, {"filing": "ask"}, None, live=False)
    inputs = replace(FOUND, rows={ITEM.signature: LEGACY})
    saved = decision_store.load(trial)
    comparison.observe(trial, inputs, list(saved.values()), {}, NOW, True, mode="ask")
    report = comparison.report(trial)
    assert report["required_authority"] == 1
    assert report["daily"][NOW.date()]["proposed_asks"] == 1
    [request] = report["requests"]
    [member] = request["members"]
    assert (member["step"], member["confirmed_bug"], member["episode"]) == ("file", True, str(ITEM.episode))
    assert saved[ITEM.key].step.action == decision_store.load(trial)[ITEM.key].step.action == "assess"
    assert not model_permission.matches(authorization.Permit(ITEM.signature, "file", ASSESS), LEGACY["check"])


@pytest.mark.parametrize(
    "check",
    [
        {**CHECK, "at": (NOW - timedelta.resolution).isoformat()},
        {**CHECK, "at": (NOW + timedelta.resolution).isoformat()},
        {**CHECK, "at": None},
        {**CHECK, "episode": "other"},
        {**CHECK, "key": ITEM.key},
        {**CHECK, "generation": decisions.GENERATION},
        {**CHECK, "verdict": "unsure"},
    ],
)
def test_a_missing_stale_or_partly_scoped_check_does_not_supply_a_verdict(
    trial: psycopg.Connection, check: dict
) -> None:
    inputs = replace(FOUND, rows={ITEM.signature: {**LEGACY, "check": check}})
    records = {ASSESS.key: ASSESS}
    assert ask_audit.observed(trial, inputs, records, "ask") == records


def test_a_shared_signature_cannot_bind_a_legacy_check(trial: psycopg.Connection) -> None:
    inputs = replace(FOUND, rows={ITEM.signature: LEGACY})
    records = {ASSESS.key: ASSESS, "other": replace(ASSESS, key="other", episode=uuid4())}
    assert ask_audit.observed(trial, inputs, records, "ask") == records


def test_rollback_cannot_inherit_a_first_trial_check(trial: psycopg.Connection) -> None:
    inputs = replace(FOUND, rows={ITEM.signature: LEGACY})
    records = {ASSESS.key: ASSESS}
    with trial.transaction(force_rollback=True):
        trial.execute("UPDATE planner.health_generation SET run_id=%s, switched_at=%s", (uuid4(), NOW))
        assert ask_audit.observed(trial, inputs, records, "ask") == records


@pytest.fixture
def checking(trial: psycopg.Connection, monkeypatch: pytest.MonkeyPatch) -> Mock:
    trial.execute(
        "INSERT INTO planner.health_problem (signature,service,level,message,state,kind,priority,first_seen,last_seen) "
        "VALUES (%s,'planner','ERROR','private','suggested','defect','high',%s,%s)",
        (ITEM.signature, NOW, NOW),
    )
    decision_store.save(trial, ASSESS, {"filing": "automatic"}, None, live=False)
    clock = Mock()
    clock.now.return_value = NOW
    monkeypatch.setattr(ask_audit, "datetime", clock)
    filing._claim(ITEM.signature, NOW, filing.AUTOMATIC)
    return clock


@pytest.mark.parametrize(
    "check,allowed",
    [(CHECK, True), (None, False), ({**CHECK, "at": (NOW - MINUTE).isoformat()}, False)],
)
def test_a_combined_check_and_filing_needs_the_actual_verdict_from_that_claim(
    trial: psycopg.Connection, checking: Mock, check: dict | None, allowed: bool
) -> None:
    trial.execute("UPDATE planner.health_problem SET assessment=%s", (Jsonb(check),))
    filing._record(ITEM.signature, "private-issue", "", filing.AUTOMATIC, {}, NOW, True)
    comparison.observe(trial, EMPTY, [ASSESS], {}, NOW, True, mode="automatic")
    assert ask_audit.complete(trial, NOW, NOW) is allowed


def test_a_legacy_retry_can_prove_a_request_avoidable(trial: psycopg.Connection, checking: Mock) -> None:
    trial.execute("UPDATE planner.health_problem SET assessment=%s", (Jsonb(CHECK),))
    filing._release(ITEM.signature, NOW, "private failure")
    inputs = replace(FOUND, rows=store.candidates(trial, NOW))
    comparison.observe(trial, inputs, [ASSESS], {}, NOW, True, mode="automatic")
    retry = NOW + timedelta(seconds=20)
    checking.now.return_value = retry
    filing._claim(ITEM.signature, retry, filing.AUTOMATIC)
    filing._record(ITEM.signature, "private-issue", "", filing.AUTOMATIC, {}, retry, True)
    comparison.observe(trial, EMPTY, [ASSESS], {}, NOW + MINUTE, True, mode="automatic")
    report = comparison.report(trial)
    [request] = report["requests"]
    assert request["automatic_alternative"] == "file" and report["avoidable"] == 1
    assert ask_audit.complete(trial, NOW, NOW + MINUTE)
    assert "private" not in str(report)


@pytest.mark.parametrize("item", [ITEM, EXPIRED, replace(ITEM, ambiguous=True)])
def test_a_completed_unpermitted_filing_between_empty_samples_blocks_the_trial(
    trial: psycopg.Connection, item: decisions.Record
) -> None:
    comparison.observe(trial, EMPTY, [], {}, NOW, True, mode="ask")
    decision_store.save(trial, item, {"filing": "ask"}, None, live=False)
    at = NOW + timedelta(seconds=10)
    ask_audit.filing_claim(trial, ITEM.signature, at, automatic=True)
    ask_audit.filing_finished(trial, ITEM.signature, at, "filed", at)
    comparison.observe(trial, EMPTY, [], {}, NOW + MINUTE, True, mode="ask")
    assert not ask_audit.complete(trial, NOW, NOW + MINUTE)


def test_an_unmatched_write_after_the_last_sample_cannot_escape_the_gate(trial: psycopg.Connection) -> None:
    comparison.observe(trial, EMPTY, [], {}, NOW, True, mode="automatic")
    at = NOW + timedelta(seconds=1)
    ask_audit.filing_claim(trial, ITEM.signature, at, automatic=True)
    ask_audit.filing_finished(trial, ITEM.signature, at, "filed", at)
    assert not ask_audit.complete(trial, NOW, NOW)
    comparison.observe(trial, EMPTY, [], {}, NOW + MINUTE, True, mode="automatic")
    assert not ask_audit.complete(trial, NOW, NOW + MINUTE)


def test_a_write_finishing_at_expiry_is_not_safe_even_without_an_ask(trial: psycopg.Connection) -> None:
    automatic = replace(ITEM, step=decisions.Step("muxxy", "file", "confirmed"))
    decision_store.save(trial, automatic, {"filing": "automatic"}, None, live=False)
    comparison.observe(trial, EMPTY, [automatic], {}, NOW, True, mode="automatic")
    ask_audit.filing_claim(trial, ITEM.signature, NOW, automatic=True)
    end = NOW + MINUTE
    expired = replace(EXPIRED, decision=replace(EXPIRED.decision, end=end))
    comparison.observe(trial, EMPTY, [expired], {ITEM.key: automatic}, end, True, mode="automatic")
    ask_audit.filing_finished(trial, ITEM.signature, NOW, "filed", end)
    assert not ask_audit.complete(trial, NOW, end)
