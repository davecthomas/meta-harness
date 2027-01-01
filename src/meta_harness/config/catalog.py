"""The running gateway's model list. Keep a complete answer across outages and service restarts."""

import asyncio
import re
from dataclasses import asdict, dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

import psycopg
from psycopg.types.json import Jsonb
from pydantic import BaseModel, BeforeValidator, Field, HttpUrl, TypeAdapter, ValidationError

from meta_harness import db, environment, errors, passes, remote, retrying
from meta_harness.run_service import routing

# deploy/vm/boot.sh gives these keys to both the planner and the gateway. Keys are by
# provider ID, never engine: the gateway's "anthropic" classifier runs on Bedrock.
PROVIDER_KEYS = {
    "anthropic": environment.ANTHROPIC_API_KEY,
    "google": environment.GOOGLE_GEMINI_API_KEY,
    "openai": environment.OPENAI_API_KEY,
    "typesafe": environment.TYPESAFE_API_KEY,
}


def configured(provider: str) -> bool:
    """Check the deployment's key when an admin chooses a model, independently of personal keys."""
    setting = PROVIDER_KEYS.get(provider)
    return setting is not None and bool(setting().strip())


# A gateway capability alone does not mean Muxxy can use every engine that offers it.
ENGINES: dict[str, tuple[str, set[str] | None]] = {
    "completions": ("completions", {"claude", "openai-responses", "google-gemini"}),
    "embeddings": ("embedding", {"openai", "google-gemini", "voyage"}),
    "speech_to_speech": ("speech", {"openai-realtime"}),
    "classification": ("classification", None),
}
ALIASES = {"openai", "anthropic"}
# Most urgent first, for both the replacement panel and sysadmin notices.
STANDINGS = ("retired", "overdue", "deprecated")
Name = Annotated[str, Field(min_length=1, pattern=r"^\S+$")]
Price = Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]
_WEB_URL = TypeAdapter(HttpUrl)


class BadCatalog(errors.OutsideError):
    """A gateway answer that must not replace the last good catalog."""


class _Engine(BaseModel):
    capability: Name
    engine: Name
    provider: Name
    default_model: Name | None
    has_known_models: bool


class _Use(BaseModel):
    capability: Name
    engines: list[Name]
    input_usd_per_1m_tokens: Price | None
    output_usd_per_1m_tokens: Price | None


def _display_text(value: object) -> str | None:
    """Missing or malformed display text must not keep a model out of the catalog."""
    if not isinstance(value, str):
        return None
    return value.strip() or None


def _provider_page(value: object) -> str | None:
    """Only offer an absolute HTTPS link without credentials."""
    page = _display_text(value)
    if not page:
        return None
    try:
        url = _WEB_URL.validate_python(page, strict=True)
    except ValidationError:
        return None
    if url.scheme != "https" or not url.host or url.username is not None or url.password is not None:
        return None
    return page


class _Entry(BaseModel):
    provider: Name
    model: Name
    status: Literal["active", "deprecated", "retired"]
    sunset_date: date | None
    recommended_replacement: Name | None
    uses: list[_Use]
    description: Annotated[str | None, BeforeValidator(_display_text)] = None
    description_url: Annotated[str | None, BeforeValidator(_provider_page)] = None


class _Answer(BaseModel):
    service_version: Name
    library_version: Name
    engines: list[_Engine]
    models: list[_Entry]


@dataclass(frozen=True)
class Engine:
    """A classifier may take a name that only its own server knows."""

    engine: str
    provider: str
    lists_models: bool


@dataclass(frozen=True)
class Model:
    """A name in the allowed list, shared by every job that can use it."""

    name: str
    provider: str
    engine: str
    model: str
    kinds: tuple[str, ...]
    status: str = "active"
    sunset_date: str | None = None
    replacement: str | None = None
    input_per_1m: str | None = None
    output_per_1m: str | None = None
    hidden: bool = False
    selectable: bool = True
    coding_output_limit: int | None = None
    default_model: str | None = None
    description: str | None = None
    description_url: str | None = None

    @property
    def available(self) -> bool:
        """Whether an admin can choose this model here. Keep the gateway's own verdict in selectable."""
        return self.selectable and configured(self.provider)

    @property
    def standing(self) -> str:
        """A missed sunset calls for attention but only a retirement stops use."""
        if self.status == "deprecated" and self.sunset_date and self.sunset_date < datetime.now(UTC).date().isoformat():
            return "overdue"
        return self.status

    def served(self) -> dict[str, Any]:
        """Keep the provider's status distinct from Muxxy's judgment that a sunset has passed."""
        return {**asdict(self), "standing": self.standing}


@dataclass(frozen=True)
class Catalog:
    models: dict[str, Model]
    engines: list[Engine]
    service_version: str
    library_version: str
    providers: frozenset[str]
    read_at: datetime | None = None

    def resolve(self, name: str) -> Model | None:
        """Look up a listed model or a typed classifier whose server supplies its own models."""
        if model := self.models.get(name):
            return model
        engine, _, typed = name.partition(":")
        if typed.strip():
            for entry in self.engines:
                if entry.engine == engine and not entry.lists_models:
                    return Model(name, entry.provider, engine, typed, ("classification",))
        return None

    def known(self, kind: str) -> set[str]:
        """Include retired names so a saved use can still be identified."""
        return {name for name, model in self.models.items() if kind in model.kinds}


# One part of a model's name that is a version number: 5, 08 or 6.1.
_NUMBER = re.compile(r"\d+(\.\d+)*")
# A part with this many digits in a row is a date, such as 20251101 or the 2024 of 2024-08-06.
_DATE_DIGITS = 4


def family(model: str) -> tuple[str, tuple[int, ...]] | None:
    """A model's family and its version, from its name: the name with its version number taken out, and the number
    for ordering. So claude-opus-5-5 and claude-opus-5-6 are one family, as are gpt-6-sol and gpt-6.1-sol, while
    gpt-6-sol and gpt-6-luna are two. None for a name that gives no version to order by: one with no number, with a
    date in it (claude-opus-4-5-20251101), or with numbers in two places.

    model: the name alone, with no engine. Two models are versions of one another only when they are also the same
    provider's, which the caller checks. This is the one place the rule is written: what offers a newer version
    reads it (replacements.offers)."""
    parts = model.split("-")
    numbered = [i for i, part in enumerate(parts) if _NUMBER.fullmatch(part)]
    if not numbered or numbered != list(range(numbered[0], numbered[-1] + 1)):
        return None
    digits = [n for i in numbered for n in parts[i].split(".")]
    if any(len(n) >= _DATE_DIGITS for n in digits):
        return None
    name = "-".join([*parts[: numbered[0]], "#", *parts[numbered[-1] + 1 :]])
    return name, tuple(int(n) for n in digits)


def _model(entry: _Entry, use: _Use, engine: str, kind: str) -> Model:
    """Keep prices with their engine, including when a classifier costs less than a text reply."""
    incoming, outgoing = use.input_usd_per_1m_tokens, use.output_usd_per_1m_tokens
    return Model(
        name=f"{engine}:{entry.model}",
        provider=entry.provider,
        engine=engine,
        model=entry.model,
        kinds=(kind,),
        description=entry.description,
        description_url=entry.description_url,
        status=entry.status,
        sunset_date=entry.sunset_date.isoformat() if entry.sunset_date else None,
        replacement=f"{engine}:{entry.recommended_replacement}" if entry.recommended_replacement else None,
        input_per_1m=str(incoming) if incoming is not None else None,
        output_per_1m=str(outgoing) if outgoing is not None else None,
        hidden=kind == "classification" and engine in ALIASES,
        selectable=entry.status != "retired"
        and (kind != "completions" or (incoming is not None and outgoing is not None)),
    )


def parse(document: Any, read_at: datetime | None = None) -> Catalog:
    """Read the offline and HTTP forms of the same catalog. Reject incomplete snapshots as a whole."""
    try:
        answer = _Answer.model_validate(document)
    except ValidationError as err:
        raise BadCatalog("The gateway returned an invalid model catalog. Check the gateway version.") from err
    listed = {(e.capability, e.engine): e for e in answer.engines}
    default_limit, own_limits = routing.output_limits()
    engines = []
    models: dict[str, Model] = {}
    for e in answer.engines:
        if e.capability != "classification":
            continue
        engines.append(Engine(e.engine, e.provider, e.has_known_models))
        if e.default_model:
            models[e.engine] = Model(
                e.engine,
                e.provider,
                e.engine,
                "",
                ("classification",),
                hidden=e.engine in ALIASES,
                default_model=e.default_model,
            )

    seen: set[str] = set()
    for entry in answer.models:
        for use in entry.uses:
            if use.capability not in ENGINES:
                continue
            kind, supported = ENGINES[use.capability]
            for engine in use.engines:
                if supported is not None and engine not in supported:
                    continue
                source = listed.get((use.capability, engine))
                if not source or source.provider != entry.provider:
                    raise BadCatalog(f"The gateway lists {entry.model} without a matching {engine} engine.")
                row = _model(entry, use, engine, kind)
                # The engine alone follows its classifier default. Keep that choice distinct
                # from pinning the named model, even when they have the same price today.
                if kind == "classification" and source.default_model == entry.model:
                    models[engine] = replace(
                        models[engine],
                        input_per_1m=row.input_per_1m,
                        output_per_1m=row.output_per_1m,
                        description=row.description,
                        description_url=row.description_url,
                    )
                if kind == "completions":
                    # The limit a run sends: the model's own number, else the default.
                    row = replace(row, coding_output_limit=own_limits.get(entry.model, default_limit))
                # Keep unpriced text visible to alerts, but never offer it through a second use as a classifier.
                seen.add(kind)
                if old := models.get(row.name):
                    if kind in old.kinds:
                        raise BadCatalog(f"The gateway lists {row.name} twice for {kind}.")
                    row = replace(row if kind == "completions" else old, kinds=(*old.kinds, kind))
                models[row.name] = row
    if missing := {kind for kind, _ in ENGINES.values()} - seen:
        raise BadCatalog(f"The gateway catalog lacks models for {', '.join(sorted(missing))}.")
    providers = frozenset(row.provider for row in (*answer.engines, *answer.models))
    return Catalog(models, engines, answer.service_version, answer.library_version, providers, read_at)


_cached: Catalog | None = None


def current(conn: psycopg.Connection | None = None) -> Catalog | None:
    """Reuse this process's parsed copy only while the database still has the same read time."""
    global _cached
    if conn is None:
        with db.session(autocommit=True) as session:
            return current(session)
    cached = _cached
    row = conn.execute(
        "SELECT read_at, CASE WHEN read_at IS DISTINCT FROM %s::timestamptz THEN document END"
        " FROM config.model_catalog WHERE slot = 'current'",
        (cached.read_at if cached else None,),
    ).fetchone()
    if not row:
        return None
    if cached and cached.read_at == row[0]:
        return cached
    result = parse(row[1], row[0])
    _cached = result
    return result


def standing(name: str) -> str | None:
    """Distinguish a name missing from the gateway's list from a provider's explicit retirement."""
    kept = current()
    if not kept:
        return None
    return kept.models[name].standing if name in kept.models else "unlisted"


def served() -> dict[str, Any]:
    """The catalog for the console. A missing first read leaves the saved choices visible."""
    kept = current()
    providers = PROVIDER_KEYS.keys() | (kept.providers if kept else set())
    return {
        "service_version": kept.service_version if kept else None,
        "library_version": kept.library_version if kept else None,
        "read_at": kept.read_at.isoformat() if kept and kept.read_at else None,
        "provider_setup": {
            provider: {
                "configured": configured(provider),
                "setting": PROVIDER_KEYS[provider].name if provider in PROVIDER_KEYS else None,
            }
            for provider in sorted(providers)
        },
        "models": [m.served() for m in kept.models.values()] if kept else [],
        "engines": [asdict(e) for e in kept.engines] if kept else [],
    }


def keep(document: Any, events: Any) -> None:
    """Update the time on every good read, but wake the console only for a different answer."""
    catalog = parse(document)
    with db.session() as conn:
        before = conn.execute(
            "SELECT service_version, document = %s FROM config.model_catalog WHERE slot = 'current'", (Jsonb(document),)
        ).fetchone()
        conn.execute(
            """INSERT INTO config.model_catalog (slot, service_version, library_version, document)
               VALUES ('current', %s, %s, %s)
               ON CONFLICT (slot) DO UPDATE SET service_version = excluded.service_version,
                  library_version = excluded.library_version, document = excluded.document, read_at = excluded.read_at""",
            (catalog.service_version, catalog.library_version, Jsonb(document)),
        )
    if not before or not before[1]:
        events.emit(
            "model_catalog_changed",
            {
                "service_version": catalog.service_version,
                "library_version": catalog.library_version,
                "from_service_version": before[0] if before else None,
            },
        )


async def refresh(events: Any, transport: Any = None) -> None:
    """Fetch registry data with the deployment's gateway key. This makes no model call."""
    url, key = environment.GATEWAY_URL(), environment.GATEWAY_API_KEY()
    if not url or not key:
        raise errors.SettingError("Set GATEWAY_URL and GATEWAY_API_KEY to read the model catalog.")
    async with remote.connect(
        "gateway", url.rstrip("/"), remote.bearer(key), timeout=15, policy=retrying.QUICK, transport=transport
    ) as gateway:
        document = await gateway.get("/v1/catalog")
    await asyncio.to_thread(keep, document, events)


def pace() -> float:
    """Retry sooner while there is no complete list to check saves against."""
    return 3600 if current() else 60


async def turn(events: Any, transport: Any = None) -> None:
    """A sunset can pass even while the gateway is down."""
    from meta_harness.config import model_alerts

    await passes.part("read model catalog", lambda: refresh(events, transport))
    await asyncio.to_thread(model_alerts.check, events)
