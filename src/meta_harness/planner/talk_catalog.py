# Created by Muxxy in run t-d340391b453a:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""What Muxxy matches a spoken request against: the settings of the `talk_find` job (config/planner.json)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from meta_harness import fallback
from meta_harness.config import ai_models

DEFAULT_CUTOFF = 0.4
DEFAULT_MOST = 5
FIX = "Set talk_find.{} in config/planner.json to a usable value, or remove it to keep {}, then restart the service"


@dataclass(frozen=True)
class Settings:
    """How close a phrase must be to a request, and how many matches are kept."""

    cutoff: float
    most: int


def _cutoff(raw: Any) -> float:
    rule = "a number from 0 to 1"
    if raw is None:
        return DEFAULT_CUTOFF
    if isinstance(raw, bool) or not isinstance(raw, int | float) or not math.isfinite(raw) or not 0 <= raw <= 1:
        return fallback.defaulted(
            "talk_find.cutoff",
            str(raw),
            DEFAULT_CUTOFF,
            rule,
            place="config:talk_find.cutoff",
            fix=FIX.format("cutoff", DEFAULT_CUTOFF),
        )
    return float(raw)


def _most(raw: Any) -> int:
    rule = "a whole number, 1 or more"
    if raw is None:
        return DEFAULT_MOST
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        return fallback.defaulted(
            "talk_find.most",
            str(raw),
            DEFAULT_MOST,
            rule,
            place="config:talk_find.most",
            fix=FIX.format("most", DEFAULT_MOST),
        )
    return raw


def settings() -> Settings:
    """`cutoff` and `most` from the file's `talk_find` key. A bad value falls back and is logged."""
    section = ai_models.planner_file().get("talk_find")
    section = section if isinstance(section, dict) else {}
    return Settings(cutoff=_cutoff(section.get("cutoff")), most=_most(section.get("most")))


def check_settings() -> None:
    """Reads the settings at startup, so a bad value is logged then."""
    settings()
