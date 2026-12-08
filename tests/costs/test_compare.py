"""The Costs page's comparison: what Muxxy's work would cost on Claude Managed Agents and on Claude Enterprise.

The harvest and the sums run against Postgres with a fake event service: no model, no Google Cloud.
"""

from datetime import date
from decimal import Decimal

import pytest
from ai_api_unified.pricing.pricing_registry import get_model_pricing
from fastapi import FastAPI
from fastapi.testclient import TestClient

from meta_harness import db, fallback, migrations, said
from meta_harness.costs import compare, run_usage, store

pytestmark = pytest.mark.db

TIERS = {
    "tiers": [
        {"name": "standard", "models": ["harness:pi-lean/openai-responses:gpt-5.6-luna", "harness:pi-lean/claude:claude-opus-5-5"]},
        {"name": "easy", "models": ["harness:pi-lean/claude:claude-sonnet-5-5"]},
    ],
    "default_tier": "standard",
}  # fmt: skip
PRICES = compare.prices(compare.seed())
DAY = date(2026, 11, 10)


@pytest.fixture(scope="module", autouse=True)
def migrated():
    try:
        with db.connect() as conn:
            migrations.apply(conn)
    except Exception as err:  # noqa: BLE001
        pytest.skip(f"no Postgres at {db.database_url()}: {err}")


@pytest.fixture
def clean():
    with db.connect(autocommit=True) as conn:
        for table in ("daily_cost", "harvest", "counted_event", "run_span", "run_tokens"):
            conn.execute(f"DELETE FROM costs.{table}")


class Events:
    def __init__(self):
        self.events: list[dict] = []

    def add(self, event_type: str, run: str, at: str, day: str = "2026-11-10", **payload) -> None:
        """A run's event. A run_provenance event names its run in its payload, as the run service writes it."""
        self.events.append(
            {
                "position": len(self.events) + 1,
                "event_id": f"e-{len(self.events) + 1}",
                "event_type": event_type,
                "run_id": None if event_type == "run_provenance" else run,
                "time_utc": f"{day}T{at}:00+00:00",
                "payload": payload,
            }
        )

    def read(self, from_position=0, limit=500, **filters):
        kinds = filters.get("event_type", "").split(",")
        return {
            "events": [e for e in self.events if e["position"] > from_position and e["event_type"] in kinds][:limit]
        }


def _call(engine: str, model: str, **tokens) -> dict:
    return {"engine": engine, "model": model, **tokens}


def _runs() -> Events:
    """r-1 runs 90 minutes on gpt-5.6-luna in the standard tier; r-2 runs 30 minutes on Claude Sonnet."""
    events = Events()
    events.add("run_provenance", "r-1", "12:00", run_id="r-1", tier="standard")
    luna = _call("openai-responses", "gpt-5.6-luna", input_tokens=600_000, output_tokens=60_000,
                 cached_input_tokens=300_000, usd="0.25")  # fmt: skip
    events.add("model_call", "r-1", "12:30", **luna)
    events.add("model_call", "r-1", "13:00", **{**luna, "input_tokens": 400_000, "cached_input_tokens": 100_000,
                                                "output_tokens": 40_000, "usd": "0.15"})  # fmt: skip
    events.add("run_finished", "r-1", "13:30")
    events.add("run_provenance", "r-2", "14:00", run_id="r-2", tier="easy")
    events.add(
        "model_call",
        "r-2",
        "14:20",
        **_call("claude", "claude-sonnet-5-5", input_tokens=1000, output_tokens=100, usd="1.00"),
    )
    events.add("run_finished", "r-2", "14:30")
    return events


def _costs(conn) -> None:
    store.record(
        conn,
        [
            store.Cost(day=DAY, source="model", item="task", usd=Decimal("10.00"), operator="a@example.com"),
            store.Cost(day=DAY, source="model", item="task", usd=Decimal("2.00"), operator="b@example.com"),
            store.Cost(day=DAY, source="cloud", item="Compute Engine", usd=Decimal("5.00")),
        ],
    )


def test_a_runs_tokens_and_span_are_harvested_once(clean):
    events = _runs()
    with db.connect(autocommit=True) as conn:
        assert run_usage.harvest(conn, events) == 7
        assert run_usage.harvest(conn, events) == 0, "an event already counted is not counted again"
        rows = {(r["tier"], r["model"]): r for r in run_usage.tokens(conn, DAY, DAY)}
        assert run_usage.hours(conn, DAY, DAY) == pytest.approx(2.0)
    luna = rows[("standard", "gpt-5.6-luna")]
    assert (luna["input_tokens"], luna["cached_input_tokens"], luna["output_tokens"]) == (1_000_000, 400_000, 100_000)
    assert luna["usd"] == Decimal("0.40")
    assert rows[("easy", "claude-sonnet-5-5")]["usd"] == Decimal("1.00")


def test_a_run_on_another_labs_model_is_priced_as_its_tiers_first_claude_model(clean):
    with db.connect(autocommit=True) as conn:
        run_usage.harvest(conn, _runs())
        _costs(conn)
        found = compare.compare(conn, DAY, DAY, TIERS, PRICES)
    opus = get_model_pricing("anthropic", "claude-opus-5-5").compute_token_cost(
        input_tokens=600_000, output_tokens=100_000, cached_input_tokens=400_000
    )
    claude_ai = Decimal("12.00") - Decimal("0.40") + opus
    assert found["other_models"] == {"paid": 0.4, "as_claude": round(float(opus), 2)}
    assert found["muxxy"] == {"ai": 12.0, "cloud": 5.0, "total": 17.0}
    assert found["managed_agents"]["ai"] == round(float(claude_ai), 2)
    assert found["managed_agents"]["hours"] == 2.0
    assert found["managed_agents"]["sessions"] == 0.16
    assert found["managed_agents"]["total"] == round(float(claude_ai + Decimal("0.16")), 2)


def test_enterprise_bills_at_least_the_minimum_seats_prorated_to_the_range(clean):
    with db.connect(autocommit=True) as conn:
        _costs(conn)
        one_day = compare.compare(conn, DAY, DAY, TIERS, PRICES)["enterprise"]
        week = compare.compare(conn, date(2026, 11, 4), DAY, TIERS, {**PRICES, "enterprise.min_seats": 1})["enterprise"]
    assert (one_day["users"], one_day["seats"]) == (2, 20), "two users still pay for the 20-seat minimum"
    assert one_day["seat_cost"] == round(20 * 20 * 12 / 365, 2)
    assert (week["seats"], week["seat_cost"]) == (2, round(2 * 20 * 7 * 12 / 365, 2))
    assert one_day["total"] == round(12.0 + 20 * 20 * 12 / 365, 2), "no run used another lab's model"


def test_a_claude_model_comes_from_the_tier_then_the_default_tier():
    assert compare.claude_model("standard", TIERS) == "claude-opus-5-5"
    assert compare.claude_model("easy", TIERS) == "claude-sonnet-5-5"
    assert compare.claude_model("review", TIERS) == "claude-opus-5-5", "a review run has no tier of its own"
    assert compare.claude_model(None, {"tiers": []}) is None


def test_a_bad_price_is_refused_on_save_and_falls_back_when_read(monkeypatch):
    bad = {"managed_agents": {"session_hour_usd": "-1"}, "enterprise": {"seat_month_usd": "twenty", "min_seats": 0}}
    reasons = compare.check(bad)
    assert [r.split(" ")[0] for r in reasons] == [
        "managed_agents.session_hour_usd",
        "enterprise.seat_month_usd",
        "enterprise.min_seats",
    ]
    assert compare.check(compare.seed()) == []
    monkeypatch.setattr(fallback, "DEFAULTED", {})
    found = compare.prices(bad)
    assert found == {
        "managed_agents.session_hour_usd": Decimal("0.08"),
        "enterprise.seat_month_usd": Decimal("20.00"),
        "enterprise.min_seats": 20,
    }
    assert set(fallback.DEFAULTED) == {f"compare_prices.{name}" for name in compare.FIELDS}


def test_only_an_admin_sees_the_comparison(clean):
    app = FastAPI()
    said.install_scrubber(app)
    admin = {"yes": True}
    compare.register(app, lambda: admin["yes"], lambda: True)
    with db.connect(autocommit=True) as conn:
        _costs(conn)
    with TestClient(app, raise_server_exceptions=False) as client:
        found = client.get("/v1/costs/compare", params={"from": "2026-11-10", "to": "2026-11-10"})
        assert found.status_code == 200, found.text
        assert found.json()["muxxy"]["total"] == 17.0 and found.json()["cloud_connected"] is True
        admin["yes"] = False
        refused = client.get("/v1/costs/compare")
        assert refused.status_code == 403 and "only an admin" in refused.text


def test_a_task_sent_back_numbers_its_runs_again_and_each_run_keeps_its_own_span(clean):
    """r-1 runs again in the task's second workflow three days later: its hours and tokens are its own."""
    events = _runs()
    events.add("run_provenance", "r-1", "09:00", day="2026-11-13", run_id="r-1", tier="easy", workflow=2)
    events.add("model_call", "r-1", "09:30", day="2026-11-13",
               **_call("claude", "claude-sonnet-5-5", input_tokens=10, output_tokens=1, usd="0.50"))  # fmt: skip
    events.add("run_finished", "r-1", "10:00", day="2026-11-13")
    events.add("run_provenance", "r-3", "11:00", day="2026-11-13", run_id="r-3", tier="easy")
    with db.connect(autocommit=True) as conn:
        run_usage.harvest(conn, events)
        assert run_usage.hours(conn, DAY, DAY) == pytest.approx(2.0), "the first workflow's runs only"
        assert run_usage.hours(conn, date(2026, 11, 13), date(2026, 11, 13)) == pytest.approx(1.0), (
            "the second workflow's run, and not r-3, which has not ended"
        )
        again = run_usage.tokens(conn, date(2026, 11, 13), date(2026, 11, 13))
    assert [(r["tier"], r["model"], r["usd"]) for r in again] == [("easy", "claude-sonnet-5-5", Decimal("0.50"))]


def test_a_claude_model_through_any_engine_is_not_priced_again_and_system_takes_no_seat(clean):
    assert compare.is_claude("bedrock", "claude-sonnet-5-5") and not compare.is_claude(
        "openai-responses", "gpt-5.6-luna"
    )
    with db.connect(autocommit=True) as conn:
        store.record(conn, [store.Cost(day=DAY, source="model", item="task", usd=Decimal("1"), operator="system")])
        assert compare.users(conn, DAY, DAY) == 0
