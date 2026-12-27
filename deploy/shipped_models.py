"""Check shipped settings against a Gateway catalog, or list changes since an older catalog.

The gateway image workflow runs this with the runner's Python and no installed packages.
It checks every model named in the files, even choices a deployment's saved settings override.
"""

import argparse
import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from pathlib import Path

PRICES_ONLY = "config/other_harnesses.json"
FILES = ("config/models.json", "config/planner.json", "config/task_policy.json", PRICES_ONLY)
KINDS = {"completions", "embeddings", "classification", "speech_to_speech"}
SEVERITY = {"active": 0, "deprecated": 1, "retired": 2}


def names(value: object, field: str = "") -> Iterator[str]:
    """Find engine:model names in jobs, fallbacks, classifiers, harness pairs and price comparisons."""
    if isinstance(value, dict):
        for key, child in value.items():
            if key == "model" and value.get("engine") and child:
                yield f"{value['engine'].strip()}:{child.strip()}"
            else:
                yield from names(child, "models" if field == "job_fallbacks" else key)
    elif isinstance(value, list):
        for child in value:
            yield from names(child, field)
    elif isinstance(value, str) and field in ("model", "models", "candidate", "reviewers"):
        value = value.strip()
        yield value.partition("/")[2] if value.startswith("harness:") else value


@dataclass(frozen=True)
class Model:
    status: str
    names: set[str]
    sunset: date | None
    replacement: str | None

    def details(self) -> str:
        sunset = self.sunset or "No date given"
        replacement = f"`{self.replacement}`" if self.replacement else "None given"
        return f"{self.status}. Sunset: {sunset}. Suggested replacement: {replacement}."


def identifier(value: str) -> str:
    """Keep catalog names on one line inside the issue's code spans and the runner's annotations."""
    if not re.fullmatch(r"[\w.:/-]+", value):
        raise ValueError("The gateway catalog has an invalid name.")
    return value


def catalog(path: Path) -> dict[tuple[str, str], Model]:
    """Keep a provider's model once, including retired ones missing from the engines' lists."""
    found = {}
    for row in json.loads(path.read_text())["models"]:
        # A model can have several uses, some outside Muxxy (such as images or text to speech).
        engines = {engine for use in row["uses"] if use["capability"] in KINDS for engine in use["engines"]}
        if not engines:
            continue
        model = identifier(row["model"])
        if row["status"] not in SEVERITY:
            raise ValueError(f"The gateway catalog gives {model} an unknown status.")
        found[identifier(row["provider"]), model] = Model(
            row["status"],
            {f"{identifier(engine)}:{model}" for engine in engines},
            date.fromisoformat(row["sunset_date"]) if row["sunset_date"] else None,
            identifier(row["recommended_replacement"]) if row["recommended_replacement"] else None,
        )
    return found


def changes(current: Path, previous: Path, shipped: dict[str, set[str]]) -> Iterator[str]:
    """List models that got worse, including ones only a deployment's saved settings might name."""
    before = catalog(previous)
    for key, model in catalog(current).items():
        old = before.get(key)
        if SEVERITY[model.status] <= SEVERITY[old.status if old else "active"]:
            continue
        files = [f"`{path}`" for path, used in shipped.items() if used & model.names]
        where = f" Shipped in {', '.join(files)}." if files else ""
        provider, name = key
        yield f"- `{name}` ({provider}): {model.details()}{where}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("catalog", type=Path)
    parser.add_argument("--since", type=Path, help="List changes since this catalog for the update issue.")
    args = parser.parse_args()
    shipped = {path: set(names(json.loads(Path(path).read_text()))) for path in FILES}
    if args.since:
        print("\n".join(changes(args.catalog, args.since, shipped)) or "No models became deprecated or retired.")
        return 0

    failed = False
    for model in catalog(args.catalog).values():
        if model.status == "active":
            continue
        for path, used in shipped.items():
            for name in sorted(used & model.names):
                error = model.status == "retired" and path != PRICES_ONLY
                failed |= error
                print(f"::{'error' if error else 'warning'} file={path}::{name} is {model.details()}")
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
