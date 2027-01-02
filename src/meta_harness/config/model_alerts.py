"""Models in use that a provider plans to withdraw, or has already withdrawn."""

from dataclasses import asdict, dataclass

from meta_harness import db, kept
from meta_harness.config import catalog, replacements, store
from meta_harness.config.catalog import STANDINGS
from meta_harness.events.client import EventClient, new_event

CHANGED = "model_standing_changed"


@dataclass(frozen=True)
class Alert:
    """The facts the Inbox keeps as they were when Muxxy sent the notice."""

    model: str
    standing: str
    sunset_date: str | None
    replacement: str | None
    used_by: list[str]


def in_use() -> list[Alert]:
    """The models in use that are going away, from the one list of what can be replaced (replacements.offers): the
    saved choices against the last complete catalog, even after a failed refresh. One alert for each engine's name,
    which is what a notice and its record are kept by."""
    current = catalog.current()
    if current is None:
        return []
    _, document = store.active_document("ai_models")
    uses = replacements.usage(document)
    going = [use.model for offer in replacements.offers(document, current) for use in offer.uses]
    alerts = [
        Alert(model.name, model.standing, model.sunset_date, model.replacement, uses[model.name])
        for model in going
        if model.standing in STANDINGS
    ]
    return sorted(alerts, key=lambda a: (STANDINGS.index(a.standing), a.sunset_date is None, a.sunset_date, a.model))


def check(events: EventClient) -> None:
    """Tell sysadmins only when a model is worse than the last notice the event service accepted."""
    alerts = in_use()
    if not alerts:
        return
    with db.session(autocommit=True) as conn:
        told = dict(conn.execute("SELECT model, standing FROM config.model_told").fetchall())
    worse = [
        alert
        for alert in alerts
        if alert.model not in told or STANDINGS.index(alert.standing) < STANDINGS.index(told[alert.model])
    ]
    if not worse:
        return
    # Append the batch before advancing any row. A failed append leaves all notices due next turn.
    events.append([new_event(CHANGED, "planner", {**asdict(a), "was": told.get(a.model)}) for a in worse])
    kept.recorded(CHANGED)
    with db.session() as conn, conn.cursor() as cur:
        cur.executemany(
            """INSERT INTO config.model_told (model, standing, told_at) VALUES (%s, %s, now())
               ON CONFLICT (model) DO UPDATE SET standing = excluded.standing, told_at = excluded.told_at""",
            [(a.model, a.standing) for a in worse],
        )
