# Created by the meta-harness in run t-23d14974fd3b:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""What each cost's money did: a run, a single call and a writing pass each record their activity."""

from decimal import Decimal

import pytest
from .test_costs import SPAN, Events, _harvest, api, clean, migrated  # noqa: F401 - fixtures

from meta_harness import db
from meta_harness.costs import activity, gateway_source
from meta_harness.costs.gateway_source import cost_of

OPERATOR = {"Authorization": "Bearer op-key"}
TASK_RUN = {"spent_usd": "2.00", "candidate": "harness:p/claude:claude-sonnet-5"}


def _by_activity() -> dict[str, Decimal]:
    with db.connect(autocommit=True) as conn:
        rows = conn.execute("SELECT activity, sum(usd) FROM costs.daily_cost GROUP BY activity").fetchall()
    return dict(rows)


def test_a_run_a_single_call_and_a_writing_pass_each_record_their_activity(clean):  # noqa: F811
    events = Events()
    events.add("attempt_finished", TASK_RUN, task_id="t-1")
    events.add("attempt_finished", {**TASK_RUN, "spent_usd": "0.50", "tier": "review"}, task_id="t-1")
    events.add("attempt_finished", {**TASK_RUN, "spent_usd": "1.00"}, task_id="t-2")
    events.add("issue_sized", {"goal_id": "g-a", "model": "claude:claude-haiku-5", "usd_cost": "0.03"})
    events.add("writing_checked", {"model": "claude:claude-haiku-5", "usd_cost": "0.004"}, task_id="t-1")
    _harvest(events)
    assert _by_activity() == {
        "coding": Decimal("2.0"),
        "pr_review": Decimal("0.5"),
        "plan": Decimal("1.0"),
        "size": Decimal("0.03"),
        "clean_up": Decimal("0.004"),
    }


def test_a_gateway_call_records_the_job_it_was_made_for():
    record = {
        "workflow_id": "talk",
        "served_by": "claude:x",
        "total_usd": "1",
        "started_at_utc": "2026-11-10T12:00:00+00:00",
    }
    assert cost_of(record, {}).activity == "talk"
    assert cost_of({**record, "workflow_id": "embed"}, {}).activity == "similar_goals"
    assert cost_of({**record, "workflow_id": "unheard-of"}, {}).activity == ""
    assert gateway_source.KINDS["talk"] == "talk"


def test_a_document_run_is_its_own_activity():
    assert activity.of_run({"task_type": "document_review"}, "standard") == "document_review"
    assert activity.of_run({"task_type": "bug"}, "fix") == "coding"


def test_the_activity_breakdown_groups_the_costs_and_names_each_one(api):  # noqa: F811
    seen = api.get("/v1/costs", params={**SPAN, "source": "model", "group_by": "activity"}, headers=OPERATOR).json()
    totals = {s["key"]: s["total"] for s in seen["series"]}
    assert (
        totals["coding"] == 2.5 and totals["pr_review"] == 0.75 and totals["plan"] == 1.25 and totals["write"] == 0.01
    )
    assert seen["labels"]["pr_review"] == "Review a pull request" and seen["labels"]["coding"] == "Write code"
    one = api.get("/v1/costs", params={**SPAN, "source": "model", "activity": "coding"}, headers=OPERATOR).json()
    assert one["total"] == 2.5 and "coding" in one["choices"]["activity"]


@pytest.mark.parametrize("key", list(activity.OF_EVENT.values()))
def test_every_activity_an_event_records_has_a_name(key):
    assert key in activity.NAMES
