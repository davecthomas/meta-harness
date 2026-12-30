"""The Costs page's comparison: what Muxxy's work would have cost on other coding harnesses.

The harvest and the sums run against Postgres with a fake event service: no model, no Google Cloud.
"""

from datetime import date
from decimal import Decimal

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from meta_harness import auth, db, fallback, migrations, said
from meta_harness.costs import compare, run_usage, store

pytestmark = pytest.mark.db

HARNESSES = compare.harnesses(compare.seed())
CLAUDE_CODE, CODEX, GEMINI_CLI = HARNESSES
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
    """r-1 runs on gpt-5.6-luna in the standard tier; r-2 runs on Claude Sonnet. Both end on DAY."""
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
    store.add(
        conn,
        "model",
        [
            store.Cost(day=DAY, source="model", item="task", usd=Decimal("10.00"), operator="a@example.com"),
            store.Cost(day=DAY, source="model", item="task", usd=Decimal("2.00"), operator="b@example.com"),
            store.Cost(day=DAY, source="cloud", item="Compute Engine", usd=Decimal("5.00")),
        ],
        0,
    )


def _price(model: str, fresh: int, output: int, cached: int = 0) -> Decimal:
    return compare.pricing(model).compute_token_cost(
        input_tokens=fresh, output_tokens=output, cached_input_tokens=cached
    )


def test_a_runs_tokens_are_harvested_once_on_the_day_it_ended(clean):
    events = _runs()
    with db.connect(autocommit=True) as conn:
        assert run_usage.harvest(conn, events) == 7
        assert run_usage.harvest(conn, events) == 0, "an event already counted is not counted again"
        rows = {r["model"]: r for r in run_usage.tokens(conn, DAY, DAY)}
    luna = rows["gpt-5.6-luna"]
    assert luna["day"] == DAY
    assert (luna["input_tokens"], luna["cached_input_tokens"], luna["output_tokens"]) == (1_000_000, 400_000, 100_000)
    assert luna["usd"] == Decimal("0.40")
    assert rows["claude-sonnet-5-5"]["usd"] == Decimal("1.00")


def test_each_harness_runs_the_same_tokens_on_its_own_model_and_adds_its_seats(clean):
    with db.connect(autocommit=True) as conn:
        run_usage.harvest(conn, _runs())
        _costs(conn)
        found = compare.compare(conn, DAY, DAY, HARNESSES)
    assert found["muxxy"] == {"daily": [17.0], "total": 17.0, "ai": 12.0, "cloud": 5.0}
    assert found["days"] == ["2026-11-10"] and found["users"] == 2
    for harness, entry in zip(HARNESSES, found["harnesses"]):
        model = harness["model"]
        tokens = _price(model, 600_000, 100_000, cached=400_000) + _price(model, 1000, 100)
        # The planner's calls that recorded no tokens (12.00 less the runs' 1.40) count at what they cost.
        seats = max(2, harness["min_seats"])
        day = Decimal("10.60") + tokens + seats * harness["seat_month_usd"] * 12 / 365
        assert entry["name"] == harness["name"] and entry["seats"] == seats
        assert entry["daily"] == [round(float(day), 2)] and entry["total"] == round(float(day), 2)
        assert entry["more"] == round(float(day / Decimal("17.0")) - 1, 4)
    assert [e["seats"] for e in found["harnesses"]] == [20, 2, 2], "two users still pay for Claude's 20 seats"


def test_a_model_with_no_cache_write_price_bills_cache_writes_as_input():
    row = {"input_tokens": 1000, "cached_input_tokens": 200, "output_tokens": 50,
           "cache_write_5m_tokens": 300, "cache_write_1h_tokens": 0}  # fmt: skip
    assert compare.priced(row, CODEX["model"]) == _price(CODEX["model"], 1100, 50, cached=200)
    claude = compare.pricing(CLAUDE_CODE["model"]).compute_token_cost(
        input_tokens=800, output_tokens=50, cached_input_tokens=200, cache_write_5m_tokens=300
    )
    assert compare.priced(row, CLAUDE_CODE["model"]) == claude, "Claude prices a cache write on its own"


def test_a_harness_is_refused_without_a_priced_model_and_falls_back_when_read(monkeypatch):
    bad = {
        "harnesses": [
            {**compare.seed()["harnesses"][0], "model": "claude:no-such-model"},
            {**compare.seed()["harnesses"][1], "seat_month_usd": "twenty", "min_seats": 0},
            {"name": "Codex", "model": "openai-responses:gpt-6-sol", "seat_month_usd": "1", "min_seats": 1},
            {"name": "Made up", "model": "nope", "seat_month_usd": "1", "min_seats": 1},
        ]
    }
    assert [r.split(" ")[0] for r in compare.check(bad)] == [
        "harnesses.1.model",
        "harnesses.2.seat_month_usd",
        "harnesses.2.min_seats",
        "harnesses.3.name",
        "harnesses.4.model",
    ]
    assert compare.check({"harnesses": []}) == ["harnesses needs 1 to 8 harnesses to compare Muxxy with"]
    assert compare.check(compare.seed()) == []
    monkeypatch.setattr(fallback, "DEFAULTED", {})
    found = compare.harnesses(bad)
    assert [h["name"] for h in found] == ["Claude Code", "Codex", "Codex"], "Made up has no shipped one to fall back on"
    assert found[0]["model"] == CLAUDE_CODE["model"]
    assert set(fallback.DEFAULTED) == {"other_harnesses.harnesses.1", "other_harnesses.harnesses.2",
                                       "other_harnesses.harnesses.4"}  # fmt: skip


def test_only_an_admin_sees_the_comparison_and_it_ends_where_the_cloud_bill_does(clean):
    """The comparison ends at the bill's last full day: Nov 11's bill is still coming in, so Nov 10."""
    app = FastAPI(dependencies=[Depends(auth.held_to_table)])
    said.install_scrubber(app)
    compare.register(app, lambda: "dave@example.com", lambda: True)
    with db.connect(autocommit=True) as conn:
        _costs(conn)
        store.add(
            conn,
            "model",
            [
                store.Cost(day=date(2026, 11, 11), source="model", item="task", usd=Decimal("1")),
                store.Cost(day=date(2026, 11, 11), source="cloud", item="Compute Engine", usd=Decimal("2")),
            ],
            0,
        )
    with TestClient(app, raise_server_exceptions=False) as client:
        found = client.get("/v1/costs/harnesses", params={"from": "2026-11-10", "to": "2026-11-12"})
        assert found.status_code == 200, found.text
        body = found.json()
        assert body["days"] == ["2026-11-10"] and body["to"] == "2026-11-10" and body["asked_to"] == "2026-11-12"
        assert body["muxxy"]["total"] == 17.0 and body["cloud_connected"] is True
        early = client.get("/v1/costs/harnesses", params={"from": "2026-11-11", "to": "2026-11-12"}).json()
        assert early["days"] == [] and early["harnesses"] == [], "the cloud bill does not reach these days yet"
        # AI alone: Muxxy's cost leaves the bill out, each harness's `more` is against it, and the days run to the
        # day asked for, since AI costs do not wait for the bill.
        ai = client.get("/v1/costs/harnesses", params={"from": "2026-11-10", "to": "2026-11-12", "source": "model"})
        assert ai.status_code == 200, ai.text
        ai = ai.json()
        assert ai["days"] == ["2026-11-10", "2026-11-11", "2026-11-12"] and ai["to"] == "2026-11-12"
        assert ai["muxxy"]["daily"] == [12.0, 1.0, 0.0] and ai["muxxy"]["total"] == 13.0
        for harness in ai["harnesses"]:
            assert abs(harness["more"] - (harness["total"] / 13.0 - 1)) < 0.001, "more is against Muxxy's AI alone"
        assert client.get("/v1/costs/harnesses", params={"source": "cloud"}).status_code == 422
        refused = client.get("/v1/costs/harnesses", headers={"X-MH-Role": "user", "X-MH-Actor": "pat@example.com"})
        assert (
            refused.status_code == 403
            and refused.json()["detail"]
            == "pat@example.com cannot see this. Only a sysadmin can see it. Ask a sysadmin."
        )


def test_a_task_sent_back_numbers_its_runs_again_and_each_run_keeps_its_own_tokens(clean):
    """r-1 runs again in the task's second workflow three days later: its tokens are its own."""
    events = _runs()
    events.add("run_provenance", "r-1", "09:00", day="2026-11-13", run_id="r-1", tier="easy", workflow=2)
    events.add("model_call", "r-1", "09:30", day="2026-11-13",
               **_call("claude", "claude-sonnet-5-5", input_tokens=10, output_tokens=1, usd="0.50"))  # fmt: skip
    events.add("run_finished", "r-1", "10:00", day="2026-11-13")
    events.add("run_provenance", "r-3", "11:00", day="2026-11-13", run_id="r-3", tier="easy")
    with db.connect(autocommit=True) as conn:
        run_usage.harvest(conn, events)
        first = run_usage.tokens(conn, DAY, DAY)
        again = run_usage.tokens(conn, date(2026, 11, 13), date(2026, 11, 13))
    assert sorted(r["model"] for r in first) == ["claude-sonnet-5-5", "gpt-5.6-luna"], "the first workflow's runs"
    assert [(r["model"], r["usd"]) for r in again] == [("claude-sonnet-5-5", Decimal("0.50"))], (
        "the second workflow's run, and not r-3, which has not ended"
    )


def test_system_healths_own_work_takes_no_seat(clean):
    with db.connect(autocommit=True) as conn:
        store.add(
            conn, "model", [store.Cost(day=DAY, source="model", item="task", usd=Decimal("1"), operator="system")], 0
        )
        assert compare.users(conn, DAY, DAY) == 0
