"""The Costs page's comparison: what the same work would cost on a lab's hosted harness, for an admin.

Muxxy pays each model's list price, so a hosted harness charges the same for its Claude calls. A run's calls to
another lab's model are priced as the Claude model its tier lists first would have charged for the same tokens,
since a Claude harness runs Claude only. A run with no tier, such as a review, uses the default tier's. A
planner call made outside a run, such as drafting a goal, records no tokens, so it counts at what it cost.

- Muxxy: the model calls and the Google Cloud bill, as the Costs page shows them.
- Claude Managed Agents: the model calls, and each run's hours at the session-hour price.
- Claude Enterprise: the model calls, and a seat a month for each user whose work cost something in the range,
  at least the plan's minimum, prorated to the range's days.

The prices are a Configuration kind, so an admin sets the ones their organization pays.
"""

import json
import logging
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable

from ai_api_unified.pricing.pricing_registry import get_model_pricing
from fastapi import Depends, FastAPI, Query

from meta_harness import db, errors, fallback, inbound, owners
from meta_harness.config.models import ENGINE_FOR_PROVIDER
from meta_harness.costs import model_source, run_usage, store
from meta_harness.work import Work

log = logging.getLogger(__name__)

KIND = "compare_prices"
PATH = Path(__file__).resolve().parents[3] / "config" / "compare_prices.json"
# The registry provider whose models are Claude, and the engine a harness reaches them through.
ANTHROPIC = "anthropic"
CLAUDE = ENGINE_FOR_PROVIDER[ANTHROPIC]
# The longest range the comparison reads, as the costs page's.
MAX_DAYS = 400
MAX_USD = Decimal("100000")
MAX_SEATS = 1_000_000
# Each price by its place in the document, as a reason names it: its kind and its published value.
FIELDS = {
    "managed_agents.session_hour_usd": "usd",
    "enterprise.seat_month_usd": "usd",
    "enterprise.min_seats": "seats",
}


def seed() -> dict[str, Any]:
    """The kind's first version: the published prices, as shipped."""
    return json.loads(PATH.read_text(encoding="utf-8"))


def _at(document: dict[str, Any], dotted: str) -> Any:
    group, _, name = dotted.partition(".")
    section = document.get(group)
    return section.get(name) if isinstance(section, dict) else None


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


def _rule(kind: str) -> str:
    return f"a dollar amount from 0 to {MAX_USD}" if kind == "usd" else f"a whole number from 1 to {MAX_SEATS}"


def check(document: dict[str, Any], others: dict[str, dict[str, Any]] | None = None) -> list[str]:
    """The save's check: each price that is missing or not a valid amount, named by its place."""
    reasons = []
    for dotted, kind in FIELDS.items():
        value = _at(document, dotted)
        if (_usd(value) if kind == "usd" else _seats(value)) is None:
            reasons.append(f"{dotted} needs {_rule(kind)}, such as {_at(seed(), dotted)}")
    return reasons


def prices(document: dict[str, Any] | None = None) -> dict[str, Any]:
    """The prices in use, by their place. A bad one falls back to the published price, and the service logs it
    and lists it in what needs the operator (fallback.py), since a wrong comparison costs nothing."""
    if document is None:
        from meta_harness.config import store as config

        document = config.current_document(KIND)
    published = seed()
    found: dict[str, Any] = {}
    for dotted, kind in FIELDS.items():
        value = _at(document, dotted)
        good = _usd(value) if kind == "usd" else _seats(value)
        if good is None:
            default = _usd(_at(published, dotted)) if kind == "usd" else _seats(_at(published, dotted))
            key, raw = f"{KIND}.{dotted}", json.dumps(value)
            if fallback.DEFAULTED.get(key, {}).get("value") != raw[:200]:
                fallback.defaulted(key, raw, default, _rule(kind))
            good = default
        found[dotted] = good
    return found


def check_settings() -> None:
    """At startup: records each comparison price that fell back, for the planner's settings report."""
    try:
        prices()
    except Exception as err:  # noqa: BLE001 - an unreadable configuration is reported; the planner still starts
        log.error(
            "the cost comparison's prices could not be read: %s. Open Configuration, Comparison prices",
            err,
            extra={"problem": "setup"},
        )


def claude_model(tier: str | None, tiers: dict[str, Any]) -> str | None:
    """The Claude model a tier lists first, else the default tier's, else None."""
    by_name = {t.get("name"): t for t in tiers.get("tiers") or [] if isinstance(t, dict)}
    for name in (tier, tiers.get("default_tier")):
        for candidate in (by_name.get(name) or {}).get("models") or []:
            engine, model = model_source.model_of(str(candidate))
            if engine == CLAUDE:
                return model
    return None


def as_claude(row: dict[str, Any], model: str) -> Decimal | None:
    """What a Claude model charges for a row's tokens, or None when its price is unknown. An answer's input
    count includes its cached tokens, which are priced at the cached rate."""
    pricing = get_model_pricing(ANTHROPIC, model)
    if pricing is None or pricing.token_rates is None:
        return None
    cached = int(row["cached_input_tokens"] or 0)
    return pricing.compute_token_cost(
        input_tokens=max(int(row["input_tokens"] or 0) - cached, 0),
        output_tokens=int(row["output_tokens"] or 0),
        cached_input_tokens=cached,
        cache_write_5m_tokens=int(row["cache_write_5m_tokens"] or 0),
        cache_write_1h_tokens=int(row["cache_write_1h_tokens"] or 0),
    )


def is_claude(engine: str, model: str) -> bool:
    """Whether a call ran on a Claude model, through the Claude engine or any other that serves one."""
    return engine == CLAUDE or get_model_pricing(ANTHROPIC, model) is not None


def users(conn: Any, first: date, last: date) -> int:
    """How many users' work cost something on the days from first to last. System health's own goals are no
    user's, so they take no seat."""
    row = conn.execute(
        "SELECT count(DISTINCT operator) FROM costs.daily_cost "
        "WHERE source = 'model' AND operator NOT IN ('', %s) AND day BETWEEN %s AND %s",
        (owners.SYSTEM, first, last),
    ).fetchone()
    return int(row[0])


def _money(amount: Decimal | float) -> float:
    return round(float(amount), 2)


def compare(conn: Any, first: date, last: date, tiers: dict[str, Any], price: dict[str, Any]) -> dict[str, Any]:
    """The comparison for the days from first to last: each harness's AI cost, its own charge and its total."""
    days = (last - first).days + 1
    ai = store.total(conn, first, last, {"source": ["model"]})
    cloud = store.total(conn, first, last, {"source": ["cloud"]})
    paid, repriced = Decimal(0), Decimal(0)
    for row in run_usage.tokens(conn, first, last):
        model = None if is_claude(row["engine"], row["model"]) else claude_model(row["tier"], tiers)
        priced = as_claude(row, model) if model else None
        if priced is not None:
            paid += Decimal(row["usd"] or 0)
            repriced += priced
    claude_ai = ai - paid + repriced
    hours = Decimal(str(run_usage.hours(conn, first, last)))
    sessions = hours * price["managed_agents.session_hour_usd"]
    working = users(conn, first, last)
    seats = max(working, price["enterprise.min_seats"])
    seat_cost = seats * price["enterprise.seat_month_usd"] * days * 12 / 365
    return {
        "from": first.isoformat(),
        "to": last.isoformat(),
        "days": days,
        "muxxy": {"ai": _money(ai), "cloud": _money(cloud), "total": _money(ai + cloud)},
        "managed_agents": {
            "ai": _money(claude_ai),
            "hours": round(float(hours), 1),
            "sessions": _money(sessions),
            "total": _money(claude_ai + sessions),
        },
        "enterprise": {
            "ai": _money(claude_ai),
            "users": working,
            "seats": seats,
            "seat_cost": _money(seat_cost),
            "total": _money(claude_ai + seat_cost),
        },
        # The runs' calls to other labs' models: what they cost, and what Claude would have charged for them.
        "other_models": {"paid": _money(paid), "as_claude": _money(repriced)},
        "prices": {
            "session_hour_usd": str(price["managed_agents.session_hour_usd"]),
            "seat_month_usd": str(price["enterprise.seat_month_usd"]),
            "min_seats": price["enterprise.min_seats"],
        },
    }


def register(app: FastAPI, admin: Callable[..., bool], cloud_connected: Callable[[], bool]) -> None:
    """Adds GET /v1/costs/compare. cloud_connected answers whether the Google Cloud bill is read."""

    @app.get("/v1/costs/compare")
    def costs_compare(
        start: date | None = Query(default=None, alias="from"),
        end: date | None = Query(default=None, alias="to"),
        is_admin: bool = Depends(admin),
    ) -> dict:
        """What the work from one day to another cost on Muxxy, and what it would cost on Claude Managed Agents
        and on Claude Enterprise. Only an admin sees it, since it counts every user's work and the cloud bill."""
        if not is_admin:
            raise inbound.NotAllowed("only an admin can see the cost comparison. Ask an admin to open it")
        last = end or datetime.now(UTC).date()
        first = start or last - timedelta(days=29)
        if first > last or (last - first).days > MAX_DAYS:
            raise errors.YoursToFix(f"give a span of 1 to {MAX_DAYS} days")
        from meta_harness.config import store as config

        tiers = config.current_document("tiers")
        with Work.for_deployment("an admin's cost comparison").run(), db.session(autocommit=True) as conn:
            found = compare(conn, first, last, tiers, prices())
        return {**found, "cloud_connected": cloud_connected()}
