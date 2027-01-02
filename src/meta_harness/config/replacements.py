"""What can be replaced among the models in use, and the swap itself.

`offers` is the one list of what can be replaced: a model in use that has a newer version, and one its provider is
taking away. The AI models page draws it, `model_alerts` tells sysadmins from it, and `replace` checks a chosen swap
against it. `swapped` is the one swap: the new model in every job, tier and classifier that used the old one.

Which model is offered: the provider's own recommendation when the gateway's list has one that can do the work.
Otherwise the newest active model of the same provider and the same family (catalog.family). One row covers a model
under every engine that uses it, such as the engine a job calls and the one a classifier calls. A place whose engine
does not run the newer model keeps the old one, and the row says so. An embedding model gets no newer version
offered, since changing one rebuilds every goal's search. One that is going away shows with the list its replacement
is picked from. The swap is an offer and never automatic, since a newer model is not always better.
"""

from collections.abc import Iterable
from copy import deepcopy
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from ai_api_unified.routing.router_config import AIRouterClassifierConfig
from pydantic import BaseModel, ValidationError

from meta_harness import inbound
from meta_harness.config import ai_models, catalog, kinds
from meta_harness.config.catalog import STANDINGS, Catalog, Model

WAIT_FOR_CATALOG = "Wait for the gateway's first complete model list and try again."
# How a swap's cost compares, cheapest first: the order the newer versions are listed in.
COSTS = ("less", "same", "more")


@dataclass(frozen=True)
class Use:
    """One model in use under one engine, with the places that use it."""

    model: Model
    places: list[ai_models.Place]

    @property
    def kinds(self) -> set[str]:
        """Every kind of work the model does here, which its replacement must do too."""
        return {place.kind for place in self.places}


def _is_tier(place: ai_models.Place) -> bool:
    return place.at.startswith(kinds.tier_place(""))


def _in_words(place: ai_models.Place) -> str:
    """A place as a sentence about a model names it: "Plan a goal and the complex tier use it"."""
    if place.at == ai_models.CLASSIFIER:
        return "the classifier"
    return f"the {place.label.removeprefix('tier ')} tier" if _is_tier(place) else place.name


def _in_use(document: dict[str, Any]) -> dict[str, list[ai_models.Place]]:
    """Each model a version uses, with its places: the jobs first, then the tiers and the classifiers, as a sentence
    lists them."""
    found = ai_models.places(document.get("router") or {}, document.get("jobs") or {})
    found.sort(key=lambda place: (place.at == ai_models.CLASSIFIER, _is_tier(place)))
    by_name: dict[str, list[ai_models.Place]] = {}
    for place in found:
        for name in dict.fromkeys(place.models):
            by_name.setdefault(name, []).append(place)
    return by_name


def usage(document: dict[str, Any]) -> dict[str, list[str]]:
    """The names a notice and a need show for each model in use."""
    return {name: [_in_words(place) for place in places] for name, places in _in_use(document).items()}


def _problem(choice: Model | None, required: set[str]) -> str | None:
    """Why a model cannot take on all the work of another."""
    # A bare classifier engine has no standing for its default model.
    if not choice or not choice.model or not ai_models.offered(choice):
        return "Pick an active model from the list."
    if not required.issubset(choice.kinds):
        return f"{choice.name} cannot do the same work. Pick another model."
    return None


def _costs(old: Model, new: Model) -> str | None:
    """Whether the newer model costs less, the same or more than the one in use: less when no price is higher and
    one is lower. None when a price is not known."""
    was, now = (old.input_per_1m, old.output_per_1m), (new.input_per_1m, new.output_per_1m)
    if None in was or None in now:
        return None
    before, after = [Decimal(str(p)) for p in was], [Decimal(str(p)) for p in now]
    if before == after:
        return "same"
    return "less" if all(b <= a for a, b in zip(before, after, strict=True)) else "more"


def _price(model: Model) -> dict[str, str | None]:
    return {"input_per_1m": model.input_per_1m, "output_per_1m": model.output_per_1m}


def _urgency(model: Model) -> tuple[Any, ...]:
    """Most urgent first, for the page and the sysadmin's notices alike."""
    return (STANDINGS.index(model.standing), model.sunset_date is None, model.sunset_date or "", model.name)


def _served_places(places: Iterable[ai_models.Place]) -> list[dict[str, str]]:
    return [{"at": at, "name": name} for at, name in dict.fromkeys((place.at, place.name) for place in places)]


@dataclass(frozen=True)
class Offer:
    """One row of what can be replaced: a model in use, under each engine that uses it, and what may take its place.

    swap: what Replace everywhere sends, each name in use to the newer model on its engine. Empty for a model that
    is going away with no newer version, whose replacement is picked from `choices`. A use the swap leaves out keeps
    the model in use, since the newer one does not run on its engine."""

    uses: list[Use]
    swap: dict[str, str]
    choices: list[str]
    current: Catalog

    @property
    def away(self) -> Model | None:
        """The model as the engine nearest its end lists it. None when no engine is taking it away."""
        going = [use.model for use in self.uses if use.model.standing in STANDINGS]
        return min(going, key=_urgency, default=None)

    @property
    def costs(self) -> str | None:
        """How the swap's cost compares, by the engine where it compares worst. None: no swap, or a price unknown."""
        found = [_costs(self.current.models[old], self.current.models[new]) for old, new in self.swap.items()]
        known = [cost for cost in found if cost is not None]
        return max(known, key=COSTS.index) if found and len(known) == len(found) else None

    def order(self) -> tuple[Any, ...]:
        """Models going away first, the nearest end first, then the newer versions from the cheapest swap."""
        if away := self.away:
            return (0, *_urgency(away))
        costs = self.costs
        return (1, COSTS.index(costs) if costs else len(COSTS), False, "", self.uses[0].model.model)

    def served(self) -> dict[str, Any]:
        """The row as the page draws it. `model` and `to` are the names for people. `names`, `swap` and `choices`
        hold each <engine>:<model>, which the replace route takes."""
        swapped_uses = [use for use in self.uses if use.model.name in self.swap]
        shown = (swapped_uses or self.uses)[0].model
        newer = self.current.models[self.swap[shown.name]] if swapped_uses else None
        kept = [use for use in self.uses if self.swap and use.model.name not in self.swap]
        away = self.away
        return {
            "model": shown.model,
            "provider": shown.provider,
            "names": [use.model.name for use in self.uses],
            "to": newer.model if newer else None,
            "swap": dict(self.swap),
            "price": _price(shown),
            "to_price": _price(newer) if newer else None,
            "costs": self.costs,
            "used_by": _served_places(place for use in self.uses for place in use.places),
            "keeps": _served_places(place for use in kept for place in use.places),
            "standing": away.standing if away else None,
            "sunset_date": away.sunset_date if away else None,
            "choices": list(self.choices),
            # Whether the replacement saves as a version of its own, so a draft cannot carry it.
            "saves_alone": any(place.replace_only for use in self.uses for place in use.places),
        }


def _recommended(members: list[Use], current: Catalog) -> dict[str, str]:
    """The provider's own recommendation, for each engine where it can take on the work."""
    swap = {}
    for use in members:
        choice = current.models.get(use.model.replacement or "")
        if choice and choice.name != use.model.name and not _problem(choice, use.kinds):
            swap[use.model.name] = choice.name
    return swap


def _newest(members: list[Use], current: Catalog) -> dict[str, str]:
    """The newest active version of the same provider's model, for each engine that lists it and where it can take on
    the work. The version is the newest that any of the engines in use offers."""
    named = catalog.family(members[0].model.model)
    if named is None:
        return {}
    family, version = named
    options: dict[str, dict[tuple[int, ...], str]] = {}
    for use in members:
        for model in current.models.values():
            other = catalog.family(model.model) if model.model else None
            if (
                other
                and other[0] == family
                and other[1] > version
                and (model.provider, model.engine) == (use.model.provider, use.model.engine)
                and not _problem(model, use.kinds)
            ):
                options.setdefault(use.model.name, {})[other[1]] = model.name
    newest = max((version for found in options.values() for version in found), default=None)
    return {name: found[newest] for name, found in options.items() if newest in found}


def _picks(use: Use, current: Catalog) -> list[str]:
    """What a model's replacement is picked from: each active model that can take on all its work, the provider's
    recommendation first."""
    fit = [m.name for m in current.models.values() if m.name != use.model.name and not _problem(m, use.kinds)]
    return sorted(fit, key=lambda name: (name != use.model.replacement, name))


def offers(document: dict[str, Any], current: Catalog | None) -> list[Offer]:
    """What can be replaced among the models a version uses: each with a newer version, and each that is going away.
    Empty until the gateway's first list arrives."""
    if current is None:
        return []
    groups: dict[tuple[str, str], list[Use]] = {}
    alone: list[Use] = []
    for name, places in _in_use(document).items():
        model = current.models.get(name)
        if model is None:
            continue
        use = Use(model, places)
        # An engine alone follows its own default, and changing an embedding model rebuilds every goal's search.
        if not model.model or "embedding" in use.kinds:
            alone.append(use)
        else:
            groups.setdefault((model.provider, model.model), []).append(use)
    found = []
    for members in groups.values():
        swap = _recommended(members, current) or _newest(members, current)
        if swap:
            found.append(Offer(members, swap, [], current))
        else:
            alone += members
    found += [Offer([use], {}, _picks(use, current), current) for use in alone if use.model.standing in STANDINGS]
    return sorted(found, key=Offer.order)


def replace_all(found: list[Offer]) -> dict[str, str]:
    """What Replace all sends: the swap of each row that costs the same or less. A row that costs more, or whose
    price is not known, is replaced only by its own button."""
    return {old: new for offer in found if offer.costs in ("less", "same") for old, new in offer.swap.items()}


def _classifiers(classifier: dict[str, Any], swaps: dict[str, str]) -> None:
    """Keep the first try's settings when two classifiers become the same model."""
    seen: set[str] = set()
    fallbacks = []
    for entry in [classifier, *(classifier.get("fallbacks") or [])]:
        old = ai_models._model(entry.get("engine"), entry.get("model"))
        name = swaps.get(old, old)
        if name in seen:
            continue
        seen.add(name)
        if old != name:
            entry["engine"], _, entry["model"] = name.partition(":")
        if entry is not classifier:
            fallbacks.append(entry)
    if classifier.get("fallbacks"):
        classifier["fallbacks"] = fallbacks


def swapped(document: dict[str, Any], replacements: dict[str, str]) -> dict[str, Any]:
    """The document with each model replaced in every job, tier and classifier that uses it: the one swap. Order
    stays, a place left naming a model twice keeps its first, and a place outside the swap is left as it is. The
    result is in the saved form (ai_models.normalized), so a tier's models are pairs on its one profile."""
    changed = deepcopy(document)
    swaps = {old: new for old, new in replacements.items() if new}
    for job in (changed.get("jobs") or {}).values():
        if swaps.keys() & set(job["models"]):
            job["models"] = list(dict.fromkeys(swaps.get(m, m) for m in job["models"]))
    router = changed.get("router") or {}
    for tier in router.get("tiers") or []:
        models = ai_models.tier_models(tier)
        if swaps.keys() & set(models):
            tier["profile"] = ai_models.tier_profile(tier)
            tier["models"] = list(dict.fromkeys(swaps.get(m, m) for m in models))
    if swaps.keys() & set(ai_models.classifiers(router)):
        _classifiers(router["classifier"], swaps)
    return ai_models.normalized(changed)


def replace(
    document: dict[str, Any], replacements: dict[str, str | None], current: Catalog | None
) -> tuple[dict[str, Any], str]:
    """The version with the chosen swaps applied together, and the note of what changed, once each is checked
    against what can be replaced now: the rows may have changed since the page showed them. The store checks the
    resulting version before it saves one.

    Raises:
        inbound.Refused: A choice no longer fits, with every reason. Nothing is applied.
    """
    if not replacements:
        raise inbound.Refused(["Pick at least one model to replace or remove."])
    rows = {use.model.name: use for offer in offers(document, current) for use in offer.uses}
    reasons = []
    for old, new in replacements.items():
        use = rows.get(old)
        if not current:
            reasons.append(f"{old}: {WAIT_FOR_CATALOG}")
        elif not use:
            reasons.append(f"{old}: This model no longer appears in Models to replace. Reload the page.")
        elif new is None:
            uses = ", ".join(_in_words(place) for place in use.places)
            reasons.append(f"{old}: Still in use by {uses}. Pick a replacement.")
        elif problem := _problem(None if new == old else current.models.get(new), use.kinds):
            reasons.append(f"{old}: {problem}")
    if reasons:
        raise inbound.Refused(reasons)
    swaps = {old: new for old, new in replacements.items() if new}
    return swapped(document, swaps), " ".join(f"Replaced {old} with {new}." for old, new in swaps.items())


# What follows stays for a console page opened before the deploy that took Allowed models off it. That page reads
# `to_replace` and calls the preview route. A later pull request removes all of it.


def to_replace(document: dict[str, Any], current: Catalog | None) -> list[dict[str, Any]]:
    """The models in use that are going away, each with its choices, as the earlier page's Models to replace reads
    them: one row for each engine's name."""
    if current is None:
        return []
    going = [use for offer in offers(document, current) for use in offer.uses if use.model.standing in STANDINGS]
    return [
        {
            "model": use.model.served(),
            "used_by": [_in_words(place) for place in use.places],
            "choices": [current.models[name].served() for name in _picks(use, current)],
        }
        for use in sorted(going, key=lambda use: _urgency(use.model))
    ]


class _Models(BaseModel, extra="allow"):
    models: list[str]


class _Tier(_Models):
    name: str


class _Classifier(BaseModel, extra="allow"):
    engine: str | None = None
    model: str | None = None


class _Chain(_Classifier):
    fallbacks: list[_Classifier] = []


class _Router(BaseModel, extra="allow"):
    tiers: list[_Tier]
    classifier: _Chain | None = None


class Draft(BaseModel, extra="allow"):
    """Check only what a swap reads. Keep other fields, even while the admin is editing them."""

    allowed: list[str] = []
    jobs: dict[str, _Models]
    router: _Router


def _classifies(changed: dict[str, Any]) -> bool:
    """Whether the worker can still build the classifiers after a swap merged two of them."""
    try:
        classifier = AIRouterClassifierConfig.model_validate(changed["router"]["classifier"])
    except ValidationError:
        return False
    return not kinds.check_classifiers(classifier)


def preview(draft: Draft, model: str, replacement: str | None, current: Catalog | None) -> dict[str, Any]:
    """For the earlier page: the models that can take one model's place in a draft, or the draft with one of them
    swapped in. It saves nothing."""
    if current is None:
        raise inbound.Refused([WAIT_FOR_CATALOG])
    # The usage index relies on distinct tier names and the known jobs' kinds of work.
    if len({tier.name for tier in draft.router.tiers}) != len(draft.router.tiers):
        raise inbound.Refused(["Give each tier a different name before replacing a model."])
    if draft.jobs.keys() - ai_models.BY_KEY.keys():
        raise inbound.Refused(["Remove unknown jobs from the draft before replacing a model."])
    document = draft.model_dump(exclude_unset=True)
    places = _in_use(document).get(model)
    if not places:
        raise inbound.Refused(["Pick an allowed model that a job, tier or classifier uses."])
    required = {place.kind for place in places}
    if "embedding" in required:
        raise inbound.Refused([ai_models.EMBEDDING_CHANGE])
    fit = {}
    for choice in current.models.values():
        if choice.name == model or _problem(choice, required):
            continue
        changed = swapped(document, {model: choice.name})
        if "classification" not in required or _classifies(changed):
            fit[choice.name] = changed
    if replacement is None:
        return {"choices": sorted(fit)}
    if replacement not in fit:
        raise inbound.Refused(["This model no longer fits. Open the list again and pick another model."])
    # That page draws Allowed models from the draft, so its list follows the swap.
    kept = [replacement if name == model else name for name in draft.allowed]
    return {"document": {**fit[replacement], "allowed": list(dict.fromkeys([*kept, *fit[replacement]["allowed"]]))}}
