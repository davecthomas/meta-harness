"""The Costs page's comparison with other coding harnesses, for an admin: what the same work would have cost on each.

Muxxy picks a model for each task. Someone working in another coding harness runs that harness's model for all of
it. So a harness's cost for a day is every token of the Muxxy runs that ended that day, priced at the harness's
model through ai-api-unified, plus the planner's model calls that recorded no tokens at what they cost, plus a
day's share of the harness's seats. Muxxy's cost for a day is its model calls, and its Google Cloud bill unless
only AI is asked for, as the Costs page shows them.

- Seats: each user whose work cost something in the days, at least the plan's minimum, at the seat's monthly price
  prorated by day.
- Muxxy's cost is its AI calls alone when asked with source=model, the Costs page's AI view, which compares AI with
  AI. Without it, Muxxy's cost adds the Google Cloud bill, and the days end at the last full day the bill covers,
  so Muxxy's cost always has its whole cloud bill in it.
- A model call's input count includes its cached reads, and its cache writes are counted apart. A harness whose
  model has no price for a cache write bills those tokens as plain input.

The harnesses are a Configuration kind (config/other_harnesses.json), so an admin adds one or sets the seat price
their organization pays. Token prices always come from ai-api-unified.
"""

import json
import logging
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable

from ai_api_unified.pricing.pricing_registry import get_model_pricing
from fastapi import Depends, FastAPI, Query

from meta_harness import db, errors, fallback, owners, spoken
from meta_harness.config.models import ENGINE_FOR_PROVIDER
from meta_harness.costs import machine, model_source, run_usage, store
from meta_harness.work import Work

log = logging.getLogger(__name__)

KIND = "other_harnesses"
PATH = Path(__file__).resolve().parents[3] / "config" / "other_harnesses.json"
PROVIDER_FOR_ENGINE = {engine: provider for provider, engine in ENGINE_FOR_PROVIDER.items()}
# The longest range the comparison reads, as the costs page's.
MAX_DAYS = 400
MAX_USD = Decimal("100000")
MAX_SEATS = 1_000_000
MAX_HARNESSES = 8
MAX_NAME = 40
DAYS_A_MONTH = Decimal(365) / Decimal(12)


def seed() -> dict[str, Any]:
    """The kind's first version: Claude Code, Codex and Gemini CLI at their published seat prices, as shipped."""
    return json.loads(PATH.read_text(encoding="utf-8"))


def _usd(value: Any) -> Decimal | None:
    """A dollar amount from 0 to MAX_USD, or None."""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    try:
        amount = Decimal(str(value).strip())
    except InvalidOperation:
        return None
    return amount if amount.is_finite() and 0 <= amount <= MAX_USD else None


def _seats(value: Any) -> int | None:
    """A whole number of seats from 1 to MAX_SEATS, or None."""
    return value if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= MAX_SEATS else None


def pricing(model: Any) -> Any:
    """ai-api-unified's price for a model named `<engine>:<model>`, as the tier editor names one, or None."""
    engine, _, name = str(model or "").partition(":")
    provider = PROVIDER_FOR_ENGINE.get(engine)
    found = get_model_pricing(provider, name) if provider and name else None
    return found if found is not None and found.token_rates is not None else None


def _problems(entry: Any) -> list[tuple[str, str]]:
    """What is wrong with one harness, as (field, reason)."""
    if not isinstance(entry, dict):
        return [("", "needs a name, a model, a seat price and the fewest seats")]
    found = []
    name = entry.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > MAX_NAME:
        found.append(("name", f"needs a name of 1 to {MAX_NAME} characters"))
    if pricing(entry.get("model")) is None:
        found.append(("model", "needs a model that ai-api-unified has a price for, named engine:model"))
    if _usd(entry.get("seat_month_usd")) is None:
        found.append(("seat_month_usd", f"needs a dollar amount from 0 to {MAX_USD}, such as 20.00"))
    if _seats(entry.get("min_seats")) is None:
        found.append(("min_seats", f"needs a whole number from 1 to {MAX_SEATS}"))
    return found


def _name(entry: Any) -> str:
    return str(entry.get("name") or "").strip().lower() if isinstance(entry, dict) else ""


def check(document: dict[str, Any], others: dict[str, dict[str, Any]] | None = None) -> list[str]:
    """The save's check: each harness that is missing a name, a priced model, a seat price or the fewest seats,
    named by its place, such as `harnesses.2.model`."""
    listed = document.get("harnesses")
    if not isinstance(listed, list) or not 1 <= len(listed) <= MAX_HARNESSES:
        return [f"harnesses needs 1 to {MAX_HARNESSES} harnesses to compare Muxxy with"]
    reasons = []
    names = [_name(entry) for entry in listed]
    for at, entry in enumerate(listed, start=1):
        for field, reason in _problems(entry):
            reasons.append(f"harnesses.{at}{'.' + field if field else ''} {reason}")
        if names[at - 1] and names.index(names[at - 1]) != at - 1:
            reasons.append(f"harnesses.{at}.name needs a name no other harness has")
    return reasons


def _in_use(entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": str(entry["name"]).strip(),
        "plan": str(entry.get("plan") or "").strip(),
        "model": str(entry["model"]),
        "seat_month_usd": _usd(entry["seat_month_usd"]) or Decimal(0),
        "min_seats": int(entry["min_seats"]),
    }


def harnesses(document: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """The harnesses in use. One that is not valid falls back to the shipped one of the same name, or is left out,
    and the service logs it and lists it in what needs the operator (fallback.py), since a wrong comparison costs
    nothing."""
    if document is None:
        from meta_harness.config import store as config

        document = config.current_document(KIND)
    shipped = {_name(entry): entry for entry in seed()["harnesses"]}
    listed = document.get("harnesses")
    if not isinstance(listed, list):
        listed = seed()["harnesses"]
    found = []
    for at, entry in enumerate(listed, start=1):
        if not _problems(entry):
            found.append(_in_use(entry))
            continue
        default = shipped.get(_name(entry))
        key, raw = f"{KIND}.harnesses.{at}", json.dumps(entry)
        if fallback.DEFAULTED.get(key, {}).get("value") != raw[:200]:
            fallback.defaulted(key, raw, default["name"] if default else "left out", "a harness with a priced model")
        if default:
            found.append(_in_use(default))
    return found


def check_settings() -> None:
    """At startup: records each harness that fell back, for the planner's settings report."""
    try:
        harnesses()
    except Exception as err:  # noqa: BLE001 - an unreadable configuration is reported; the planner still starts
        log.error(
            "the harnesses the costs are compared with could not be read: %s. Open Configuration, Other harnesses",
            err,
            extra={"problem": "setup", "fix_at": "config:other_harnesses"},
        )


def priced(row: dict[str, Any], model: str) -> Decimal:
    """What a harness's model charges for a row of tokens. An input count includes its cached reads. A model with
    no price for a cache write bills those tokens as plain input, as OpenAI and Google do."""
    price = pricing(model)
    rates = price.token_rates
    cached = int(row["cached_input_tokens"] or 0)
    fresh = max(int(row["input_tokens"] or 0) - cached, 0)
    written_5m = int(row["cache_write_5m_tokens"] or 0)
    written_1h = int(row["cache_write_1h_tokens"] or 0)
    if not rates.cache_write_5m_per_1m:
        fresh, written_5m = fresh + written_5m, 0
    if not rates.cache_write_1h_per_1m:
        fresh, written_1h = fresh + written_1h, 0
    return price.compute_token_cost(
        input_tokens=fresh,
        output_tokens=int(row["output_tokens"] or 0),
        cached_input_tokens=cached,
        cache_write_5m_tokens=written_5m,
        cache_write_1h_tokens=written_1h,
    )


def users(conn: Any, first: date, last: date) -> int:
    """How many users' work cost something on the days from first to last. System health's own goals are no
    user's, so they take no seat."""
    row = conn.execute(
        "SELECT count(DISTINCT operator) FROM costs.daily_cost "
        "WHERE source = 'model' AND operator NOT IN ('', %s) AND day BETWEEN %s AND %s",
        (owners.SYSTEM, first, last),
    ).fetchone()
    return int(row[0]) if row else 0


def cloud_through(conn: Any) -> date | None:
    """The last full day the cloud bill covers: the day before the newest it has costs for, since Google Cloud's
    export goes on adding to its newest day for a day or more. None before the bill has any day."""
    row = conn.execute("SELECT max(day) FROM costs.daily_cost WHERE source = 'cloud'").fetchone()
    return row[0] - timedelta(days=1) if row and row[0] else None


def _money(amount: Decimal | float) -> float:
    return round(float(amount), 2)


def compare(
    conn: Any, first: date, last: date, others: list[dict[str, Any]], with_cloud: bool = True
) -> dict[str, Any]:
    """Each day's cost on Muxxy and on each harness for the same work, from first to last, and each harness's
    total over Muxxy's less one (`more`: 0.62 for 62% more, -0.1 for 10% less). Muxxy's cost adds its cloud bill
    when with_cloud, and is its AI calls alone otherwise."""
    days = [first + timedelta(days=n) for n in range((last - first).days + 1)]
    at = {day: n for n, day in enumerate(days)}
    model, cloud = [Decimal(0)] * len(days), [Decimal(0)] * len(days)
    for day, source, usd in store.by_day(conn, first, last, "source", {}):
        if day in at:
            (cloud if source == "cloud" else model)[at[day]] += Decimal(usd)
    used = run_usage.tokens(conn, first, last)
    working = users(conn, first, last)
    muxxy = [m + c for m, c in zip(model, cloud)] if with_cloud else list(model)
    total = sum(muxxy, Decimal(0))
    found = []
    for harness in others:
        daily = list(model)
        for row in used:
            if row["day"] in at:
                daily[at[row["day"]]] += priced(row, harness["model"]) - Decimal(row["usd"] or 0)
        seats = max(working, harness["min_seats"])
        seat_day = seats * harness["seat_month_usd"] / DAYS_A_MONTH
        daily = [max(amount, Decimal(0)) + seat_day for amount in daily]
        spent = sum(daily, Decimal(0))
        found.append(
            {
                "name": harness["name"],
                "plan": harness["plan"],
                "model": model_source.model_of(harness["model"])[1],
                "seats": seats,
                "seat_month_usd": str(harness["seat_month_usd"]),
                "daily": [_money(amount) for amount in daily],
                "total": _money(spent),
                "more": round(float(spent / total) - 1, 4) if total > 0 else None,
            }
        )
    return {
        "from": first.isoformat(),
        "to": last.isoformat(),
        "days": [day.isoformat() for day in days],
        "muxxy": {
            "daily": [_money(amount) for amount in muxxy],
            "total": _money(total),
            "ai": _money(sum(model, Decimal(0))),
            "cloud": _money(sum(cloud, Decimal(0))),
        },
        "users": working,
        "harnesses": found,
    }


HARNESSES_SPOKEN = spoken.Spoken(
    "Compares what the work cost on Muxxy with what it would have cost on each other coding harness.",
    ("compare Muxxy with other harnesses", "what would this cost on another harness", "how do our costs compare"),
)


def register(app: FastAPI, operator: Callable[..., str], cloud_connected: Callable[[], bool]) -> None:
    """Adds GET /v1/costs/harnesses, which only whoever reads the comparison reaches (access_levels.HARNESS_COMPARISON,
    held by every service's app: auth.held_to_table). cloud_connected answers whether the Google Cloud bill is
    read."""

    @app.get("/v1/costs/harnesses", openapi_extra=spoken.route(HARNESSES_SPOKEN))
    def costs_against_harnesses(
        start: date | None = Query(default=None, alias="from"),
        end: date | None = Query(default=None, alias="to"),
        source: str | None = Query(default=None, pattern="^model$"),
        who: str = Depends(operator),
    ) -> dict:
        """What the work from one day to another cost on Muxxy, and what the same work would have cost on each
        other coding harness. Only a sysadmin sees it, since it counts every user's work and the cloud bill. With
        source=model, Muxxy's cost is its AI calls alone and the days run to the day asked for. Otherwise it adds
        the cloud bill, and when the bill is read the days end at the last full day it covers; asked_to is the day
        asked for, and days is empty when the bill does not reach the first day yet."""
        last = end or datetime.now(UTC).date()
        first = start or last - timedelta(days=29)
        if first > last or (last - first).days > MAX_DAYS:
            raise errors.YoursToFix(f"give a span of 1 to {MAX_DAYS} days")
        connected = cloud_connected()
        with_cloud = source is None
        with (
            Work.for_deployment("an admin's comparison with other harnesses").run(),
            db.session(autocommit=True) as conn,
        ):
            through = cloud_through(conn) if connected and with_cloud else None
            ends = min(last, through) if through else last
            found = compare(conn, first, ends, harnesses(), with_cloud) if ends >= first else None
            marks = machine.marks(conn, first, ends) if ends >= first else []
        if found is None:
            empty = {"daily": [], "total": 0.0, "ai": 0.0, "cloud": 0.0}
            found = {
                "from": first.isoformat(),
                "to": first.isoformat(),
                "days": [],
                "muxxy": empty,
                "users": 0,
                "harnesses": [],
            }
        return {**found, "asked_to": last.isoformat(), "cloud_connected": connected, "marks": marks}
