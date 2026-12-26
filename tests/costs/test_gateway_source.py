"""The Costs page counts each model call once: from the event that records its cost, or else, as for a call that
failed, from the gateway's own record of it, by the user and the repo that record names."""

import json
import re
from datetime import date
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest

from meta_harness import db, environment, migrations, spend, user_keys
from meta_harness.config import ai_models
from meta_harness.costs import gateway_source, model_source, store

ROOT = Path(__file__).resolve().parents[2]
DAVE = "dave@example.com"
PEOPLE = {user_keys.user_id(DAVE): DAVE}
DAY = date(2026, 12, 15)


def _record(request_id: str, workflow: str | None, **fields) -> dict:
    """A request's record as the gateway writes it to its cost file."""
    return {
        "timestamp": 1797299373.35,
        "event": "ai_api_request_cost",
        "request_id": request_id,
        "status": "ok",
        "started_at_utc": "2026-12-15T01:49:31.271473+00:00",
        "caller_id": "meta-harness:" + user_keys.user_id(DAVE),
        "workflow_id": workflow,
        "served_by": "claude:claude-sonnet-5-5",
        "total_usd": "0.25",
        "tag_project": "acme/web",
        **fields,
    }


def test_a_call_an_event_records_and_a_runs_call_are_left_to_the_events():
    assert gateway_source.counted(_record("a", "talk"))
    assert not gateway_source.counted(_record("b", spend.RECORDED + "goal_drafted"))
    assert not gateway_source.counted(_record("c", "t-1", tag_run_id="t-1:run-1"))
    assert not gateway_source.counted(_record("c", "t-1", tag_run_id="t-1:run-1", status="error"))
    # No event holds what a failed call cost.
    assert gateway_source.counted(_record("e", spend.RECORDED + "goal_drafted", status="error"))
    assert gateway_source.counted(_record("f", "talk", status="error"))
    # From before Muxxy named what each call was for: it cannot be told from a call an event counted.
    assert not gateway_source.counted(_record("d", None))
    assert not gateway_source.counted({"event": "ai_api_call_cost", "workflow_id": "talk"})


@pytest.mark.parametrize("job", ["talk", "chatroom"])
def test_a_call_reads_as_a_cost_of_its_user_repo_model_and_kind(job: str) -> None:
    cost = gateway_source.cost_of(_record("a", job), PEOPLE)
    assert (cost.source, cost.item, cost.usd, cost.day) == ("model", job, Decimal("0.25"), DAY)
    assert cost.activity == job
    assert (cost.operator, cost.repo, cost.engine, cost.model) == (DAVE, "acme/web", "claude", "claude-sonnet-5-5")
    # Muxxy's own work, and an id no user has, are the deployment's.
    assert gateway_source.cost_of(_record("b", "embed", caller_id="meta-harness"), PEOPLE).operator == ""
    assert gateway_source.cost_of(_record("c", "write", caller_id="meta-harness:u-gone"), PEOPLE).operator == ""


@pytest.mark.parametrize(
    ("event", "item", "activity"),
    [
        ("goal_drafted", "planning", "write"),
        ("issue_sized", "planning", "size"),
        ("narrative_written", "narratives", "report"),
        ("writing_checked", "writing", "clean_up"),
    ],
)
def test_a_failed_call_is_a_cost_of_its_events_kind_and_activity(event: str, item: str, activity: str) -> None:
    # The gateway names no model for a request no model answered.
    failed = _record("a", spend.RECORDED + event, status="error", served_by=None)
    cost = gateway_source.cost_of(failed, PEOPLE)
    assert (cost.item, cost.activity, cost.usd) == (item, activity, Decimal("0.25"))
    assert (cost.operator, cost.repo, cost.engine, cost.model) == (DAVE, "acme/web", "", "")


def test_every_job_has_a_kind():
    jobs = {job.key for job in ai_models.JOBS} | {"speech", "embed"}
    assert not jobs - set(gateway_source.KINDS), "give each new job its kind on the Costs page in KINDS"


def test_each_event_the_costs_page_counts_marks_the_calls_whose_cost_it_records():
    """A call an event records is marked so, or the gateway's record of it would be counted a second time."""
    marked: set[str] = set()
    for path in (ROOT / "src/meta_harness").rglob("*.py"):
        marked |= set(re.findall(r'spend\.(?:records|recorded_on)\("([a-z_]+)"\)', path.read_text()))
    counted = set(model_source.EVENT_TYPES.split(",")) - {"attempt_finished"}
    assert not counted - marked, "mark the model calls each counted event records with spend.records"
    assert not marked - counted, "a mark names an event the Costs page does not count"


def test_the_planner_reads_the_cost_file_the_gateway_writes():
    unit = (ROOT / "deploy/vm/units/mh-gateway@.service").read_text()
    path = unit.split("Environment=HTTP_COST_LOG_PATH=", 1)[1].split()[0]
    assert environment.MH_GATEWAY_COST_LOG.default == path


@pytest.fixture
def conn():
    try:
        with db.connect() as setup:
            migrations.apply(setup)
        connection = db.connect(autocommit=True)
    except Exception as err:  # noqa: BLE001 - any failure to connect means no database for this run
        pytest.skip(f"no Postgres at {db.database_url()}: {err}")
    with connection:
        for table in ("daily_cost", "hourly_cost", "harvest", "counted_event"):
            connection.execute(f"DELETE FROM costs.{table}")
        yield connection


def _write(path: Path, *records: dict, tail: str = "") -> None:
    with path.open("a") as file:
        file.writelines(json.dumps(r) + "\n" for r in records)
        file.write(tail)


def test_a_harvest_counts_each_unrecorded_call_once_by_its_user_and_repo(conn, tmp_path):
    log = tmp_path / "cost-events.jsonl"
    _write(
        log,
        _record("talked", "talk"),
        _record("drafted", spend.RECORDED + "goal_drafted"),
        _record("ran", "t-1", tag_run_id="t-1:run-1"),
        {"event": "ai_api_call_cost", "workflow_id": "talk", "total_usd": "9"},
        # The gateway is still writing the last line: it waits for the next harvest.
        tail='{"event": "ai_api_request_cost", "started_at_utc": "2026-12-15T02:00:00+00:00", "request_id": "half',
    )

    assert gateway_source.harvest(conn, str(log), PEOPLE) == 1
    found = store.top(conn, DAY, DAY, "operator", {}, 10)
    assert [(who, usd) for who, usd in found] == [(DAVE, Decimal("0.25"))]
    assert store.top(conn, DAY, DAY, "repo", {}, 10)[0][0] == "acme/web"

    # The half line, finished, and a new call: each counted once, and nothing counted again.
    _write(log, tail='", "workflow_id": "speech", "total_usd": "0.5", "caller_id": "meta-harness"}\n')
    _write(log, _record("asked", "report"))
    assert gateway_source.harvest(conn, str(log), PEOPLE) == 2
    assert gateway_source.harvest(conn, str(log), PEOPLE) == 0
    assert store.total(conn, DAY, DAY, {}) == Decimal("1.00")

    # A file replaced by a shorter one is read again from its start; what was counted stays counted once.
    log.write_text(json.dumps(_record("talked", "talk")) + "\n")
    assert gateway_source.harvest(conn, str(log), PEOPLE) == 0
    assert store.total(conn, DAY, DAY, {}) == Decimal("1.00")


def test_a_harvest_counts_a_failed_call_once_and_leaves_the_answered_one_to_its_event(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    log = tmp_path / "cost-events.jsonl"
    drafts = spend.RECORDED + "goal_drafted"
    _write(log, _record("failed", drafts, status="error", total_usd="0.10"), _record("answered", drafts))

    assert gateway_source.harvest(conn, str(log), PEOPLE) == 1
    assert gateway_source.harvest(conn, str(log), PEOPLE) == 0
    assert store.top(conn, DAY, DAY, "kind", {}, 10) == [("planning", Decimal("0.10"))]
    assert store.top(conn, DAY, DAY, "activity", {}, 10) == [("write", Decimal("0.10"))]


def test_no_cost_file_is_nothing_to_harvest(conn, tmp_path):
    assert gateway_source.harvest(conn, str(tmp_path / "none.jsonl"), PEOPLE) == 0
    assert gateway_source.harvest(conn, "", PEOPLE) == 0


def test_a_line_that_is_not_json_is_skipped_and_a_record_with_no_start_or_cost_still_reads(conn, tmp_path, caplog):
    log = tmp_path / "cost-events.jsonl"
    no_start = {k: v for k, v in _record("ended", "talk").items() if k != "started_at_utc"}
    log.write_text(
        "not json\n" + json.dumps(no_start) + "\n" + json.dumps(_record("free", "talk", total_usd="?")) + "\n"
    )

    assert gateway_source.harvest(conn, str(log), PEOPLE) == 2
    assert "not JSON" in caplog.text
    # With no start, the time it was written; a cost that is no number is nothing, and adds no row.
    assert store.total(conn, DAY, DAY, {}) == Decimal("0.25")
    cost = gateway_source.cost_of({"timestamp": 1797299373.35, "total_usd": "?"}, PEOPLE)
    assert (cost.day, cost.usd) == (DAY, Decimal(0))
