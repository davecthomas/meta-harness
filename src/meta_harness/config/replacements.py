"""The AI models replacement panel and the edits it accepts against the active, upgraded document."""

from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from meta_harness import inbound
from meta_harness.config import ai_models
from meta_harness.config.catalog import STANDINGS, Catalog, Model


def _work(document: dict[str, Any]) -> dict[str, dict[str, str]]:
    """Index each job, tier and classifier by model, keeping the kind of work that needs a replacement."""
    uses = ai_models.uses(document.get("router", {}), document.get("jobs", {}))
    work: dict[str, dict[str, str]] = {}
    # A notice reads as a sentence: "Plan a goal and the complex tier use it."
    for label in sorted(uses, key=lambda key: (key == "the classifiers", key.startswith("tier "))):
        kind, names = uses[label]
        if label.startswith("tier "):
            label = f"the {label.removeprefix('tier ')} tier"
            kind = "coding"
        elif label == "the classifiers":
            label = "the classifier"
        for name in names:
            work.setdefault(name, {})[label] = kind
    return work


def usage(document: dict[str, Any]) -> dict[str, list[str]]:
    """The names the panel, notices and needs show for each model in use."""
    return {name: list(uses) for name, uses in _work(document).items()}


@dataclass(frozen=True)
class _Row:
    model: Model
    uses: dict[str, str]
    providers: set[str]

    def problem(self, choice: Model | None) -> str | None:
        """Why a choice cannot appear on this row or be saved from a page opened earlier."""
        # A bare classifier engine has no standing for its default model.
        if not choice or not choice.model or choice.hidden or not choice.selectable or choice.standing != "active":
            return "Pick an active model from the list."
        if choice.provider not in self.providers:
            return f"Turn on {choice.provider} in Allowed models first, or pick another model."
        # For an unused model, preserve the kinds of work it allowed.
        required = set(self.uses.values() or self.model.kinds)
        if "coding" in required:
            if choice.coding_output_limit is None:
                return f"{choice.name} has no coding output limit. Pick another model."
            required.remove("coding")
            required.add("completions")
        if not required.issubset(choice.kinds):
            return f"{choice.name} cannot do the same work. Pick another model."
        return None

    def served(self, catalog: Catalog) -> dict[str, Any]:
        choices = [m for m in catalog.models.values() if not self.problem(m)]
        choices.sort(key=lambda m: (m.name != self.model.replacement, m.name))
        return {"model": self.model.served(), "used_by": list(self.uses), "choices": [m.served() for m in choices]}


def _rows(document: dict[str, Any], catalog: Catalog) -> dict[str, _Row]:
    """Only the saved allowed list turns providers on, even when a replacement would join it."""
    allowed = [catalog.models[name] for name in document["allowed"] if name in catalog.models]
    providers = {model.provider for model in allowed}
    work = _work(document)
    return {m.name: _Row(m, work.get(m.name, {}), providers) for m in allowed if m.standing in STANDINGS}


def to_replace(document: dict[str, Any], catalog: Catalog | None) -> list[dict[str, Any]]:
    """Show every allowed model due to stop working, in the same order as the needs."""
    if catalog is None:
        return []
    rows = _rows(document, catalog).values()
    ordered = sorted(
        rows,
        key=lambda r: (
            STANDINGS.index(r.model.standing),
            r.model.sunset_date is None,
            r.model.sunset_date,
            r.model.name,
        ),
    )
    return [row.served(catalog) for row in ordered]


def _check(document: dict[str, Any], replacements: dict[str, str | None], catalog: Catalog | None) -> None:
    """Refuse the entire edit if even one row has changed since the operator picked it."""
    if not replacements:
        raise inbound.Refused(["Pick at least one model to replace or remove."])
    rows = _rows(document, catalog) if catalog else {}
    reasons = []
    for old, new in replacements.items():
        row = rows.get(old)
        if not catalog:
            reasons.append(f"{old}: Wait for the gateway's first complete model list and try again.")
        elif not row:
            reasons.append(f"{old}: This model no longer appears in Models to replace. Reload the page.")
        elif new is None:
            if row.uses:
                reasons.append(f"{old}: Still in use by {', '.join(row.uses)}. Pick a replacement.")
        elif problem := row.problem(catalog.models.get(new)):
            reasons.append(f"{old}: {problem}")
    if reasons:
        raise inbound.Refused(reasons)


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


def replaced(
    document: dict[str, Any], replacements: dict[str, str | None], catalog: Catalog | None
) -> tuple[dict[str, Any], str]:
    """Apply the chosen rows together. The store checks the resulting settings before saving one version."""
    _check(document, replacements, catalog)
    changed = deepcopy(document)
    swaps = {old: new for old, new in replacements.items() if new is not None}
    changed["allowed"] = list(dict.fromkeys(new for m in document["allowed"] if (new := replacements.get(m, m))))
    for job in changed.get("jobs", {}).values():
        job["models"] = list(dict.fromkeys(swaps.get(m, m) for m in job["models"]))
    router = changed.get("router", {})
    for tier in router.get("tiers", []):
        pairs = [ai_models.split(pair) for pair in tier["models"]]
        if any(m in swaps for _, m in pairs):
            tier["models"] = list(dict.fromkeys(f"harness:{profile}/{swaps.get(m, m)}" for profile, m in pairs))
    if swaps.keys() & set(ai_models.classifiers(router)):
        _classifiers(router["classifier"], swaps)
    note = " ".join(
        f"Replaced {old} with {new}." if new else f"Removed {old} from allowed models."
        for old, new in replacements.items()
    )
    return changed, note
