"""The numbers that decide a Muxxy dev's trust level: the `trust` configuration kind (planner/trust.py reads them).

- `to_start`: how many of a new dev's changes the sysadmin reviews before the dev has a score.
- `last`: how many of the dev's latest entries the score is the share of.
- `trusted_percent`: the share approved, in percent, at which the dev is trusted.
- `spot_check_one_in`: of a trusted dev's changes, one in this many waits for the sysadmin.

Only a sysadmin reads them (access_levels.TABLE): a dev who knew them could steer their own level. A document the
check refuses stops the read, and what asked it: a default taken in its place could trust someone the sysadmin
does not.
"""

import json
from dataclasses import asdict, dataclass
from typing import Any

from meta_harness import errors
from meta_harness.run_service.paths import REPO_ROOT

KIND = "trust"
PATH = REPO_ROOT / "config" / "trust.json"

# Each number's range, with what it is. None may be 0: with no change reviewed first, or no spot check, nobody would
# ever look at a dev's work.
RANGES: dict[str, tuple[int, int, str]] = {
    "to_start": (1, 100, "how many of a new dev's changes you review first"),
    "last": (1, 100, "how many of a dev's latest entries the score counts"),
    "trusted_percent": (1, 100, "the share approved that makes a dev trusted"),
    "spot_check_one_in": (1, 100, "how often a trusted dev's change waits for you"),
}


class BadNumbers(errors.SettingError, ValueError):
    """The saved trust numbers cannot be used, so no level can be worked out."""

    fix_at = f"config:{KIND}"


@dataclass(frozen=True)
class Numbers:
    """The trust numbers in effect."""

    to_start: int
    last: int
    trusted_percent: int
    spot_check_one_in: int

    def as_document(self) -> dict[str, int]:
        """The numbers as the configuration kind keeps them."""
        return asdict(self)


def seed() -> dict[str, Any]:
    """The kind's first version, as shipped."""
    return json.loads(PATH.read_text(encoding="utf-8"))


def check(document: dict[str, Any], others: dict[str, dict[str, Any]] | None = None) -> list[str]:
    """The save's check: each number that is missing, not whole or outside its range, and each key that is no
    setting."""
    reasons = []
    for name, (least, most, what) in RANGES.items():
        value = document.get(name)
        if isinstance(value, bool) or not isinstance(value, int) or not least <= value <= most:
            reasons.append(f"{name} needs {what}, a whole number from {least} to {most}")
    reasons += [f"{name} is no trust setting: remove it" for name in document if name not in RANGES]
    return reasons


def numbers() -> Numbers:
    """The trust numbers in effect, read each time.

    Raises:
        BadNumbers: The saved document cannot be used. It names each number to fix.
    """
    from meta_harness.config import store

    document = store.current_document(KIND)
    if reasons := check(document):
        raise BadNumbers(
            f"the trust settings cannot be used: {'; '.join(reasons)}. Fix them under Configuration, Trust"
        )
    return Numbers(**{name: int(document[name]) for name in RANGES})
